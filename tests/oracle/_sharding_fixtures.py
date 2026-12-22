"""The sharding layers and storage variants Effect's ``Sharding.test.ts``
builds its cases on (``TestSharding``, ``CappedSharding``,
``UnregisteredSharding``, ``Layer.updateService`` over the storage), shared
by the ``test_sharding*`` modules."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Never, cast

import pyfect as fx
from pyfect import exit as Exit
from pyfect import metric
from pyfect.clock import Clock, ClockService
from pyfect.cluster import (
    message_storage,
    runner_health,
    runner_storage,
    runners,
    sharding,
    sharding_config,
    snowflake,
)
from pyfect.cluster._active_teardowns import ActiveTeardowns
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.entity_id import EntityId
from pyfect.cluster.envelope import make_request
from pyfect.cluster.message import OutgoingRequest
from pyfect.cluster.message_storage import (
    MemoryDriver,
    MemoryDriverService,
    MemoryEncoded,
    MemoryTransaction,
    MessageStorage,
    MessageStorageService,
    make_encoded,
)
from pyfect.cluster.reply import Encoded as ReplyEncoded
from pyfect.cluster.sharding_config import ShardingConfig
from pyfect.cluster.snowflake import Snowflake
from pyfect.context import Context
from pyfect.duration import millis

from ._cluster_entities import TestEntity, test_entity_no_state, test_entity_state_layer

test_config = sharding_config.layer(
    replace(
        sharding_config.DEFAULTS,
        entity_mailbox_capacity=10,
        entity_termination_timeout=millis(0),
        entity_message_poll_interval=millis(5000),
        send_retry_interval=millis(100),
    )
)

test_sharding_without_state = (
    test_entity_no_state.pipe(fx.layer.provide_merge(sharding.layer))
    .pipe(fx.layer.provide(runner_health.layer_noop))
    .pipe(fx.layer.provide(runner_storage.layer_memory))
)

test_sharding_without_runners = test_sharding_without_state.pipe(
    fx.layer.provide_merge(test_entity_state_layer)
)

test_sharding_without_storage = test_sharding_without_runners.pipe(
    fx.layer.provide(runners.layer_noop)
).pipe(fx.layer.provide(test_config))

restart_env = test_sharding_without_state.pipe(fx.layer.provide(runners.layer_noop)).pipe(
    fx.layer.provide(test_config)
)
"""A runner over storage and entity state that outlive it."""

restart_storage = fx.layer.merge(
    message_storage.layer_memory.pipe(fx.layer.provide(test_config)), test_entity_state_layer
)

test_sharding = test_sharding_without_storage.pipe(
    fx.layer.provide_merge(message_storage.layer_memory)
).pipe(fx.layer.provide(test_config))


def active_teardowns(service: sharding.ShardingService) -> ActiveTeardowns:
    """The teardowns ``service`` tracks (Effect's ``CurrentActiveTeardowns`` in its tests)."""
    return cast("Any", service)._state.active_teardowns


# --- storage and config variants -------------------------------------------------------------


def make_config(**changes: Any) -> fx.Layer[ShardingConfig]:
    defaults: dict[str, Any] = {
        "entity_mailbox_capacity": 10,
        "entity_termination_timeout": millis(0),
        "entity_message_poll_interval": millis(5000),
        "send_retry_interval": millis(100),
    }
    return sharding_config.layer(replace(sharding_config.DEFAULTS, **(defaults | changes)))


def patched[S](service: S, **methods: Callable[..., Any]) -> S:
    """``service`` with ``methods`` replaced, sharing its state (Effect's
    ``{ ...storage, method }``)."""
    patched: Any = copy.copy(service)
    namespace: dict[str, Any] = {"__slots__": ()}
    for name, method in methods.items():
        namespace[name] = _delegate(method)
    patched.__class__ = type("Patched", (type(service),), namespace)
    return patched


def _delegate(method: Callable[..., Any]) -> Callable[..., Any]:
    def call(_self: object, *args: Any, **kwargs: Any) -> Any:
        return method(*args, **kwargs)

    return call


def update_storage(
    transform: Callable[[MessageStorageService], MessageStorageService],
) -> fx.Layer[MessageStorage, Never, MessageStorage]:
    """Effect's ``Layer.updateService(MessageStorage, transform)``."""
    return fx.layer.effect(MessageStorage, MessageStorage().map(transform))


def capped(
    transform: Callable[[MessageStorageService], MessageStorageService] | None = None,
    **changes: Any,
) -> fx.Layer[Any, Never, Never]:
    config = make_config(**changes)
    built = test_sharding_without_runners.pipe(fx.layer.provide(runners.layer_noop)).pipe(
        fx.layer.provide(config)
    )
    if transform is not None:
        built = built.pipe(fx.layer.provide(update_storage(transform)))
    return built.pipe(fx.layer.provide_merge(message_storage.layer_memory)).pipe(
        fx.layer.provide(config)
    )


def unregistered(**changes: Any) -> fx.Layer[Any, Never, Never]:
    config = make_config(**changes)
    return (
        sharding.layer.pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide_merge(message_storage.layer_memory))
        .pipe(fx.layer.provide(config))
    )


def without_storage_updated(
    transform: Callable[[MessageStorageService], MessageStorageService],
) -> fx.Layer[Any, Never, Never]:
    return (
        test_sharding_without_storage.pipe(fx.layer.provide(update_storage(transform)))
        .pipe(fx.layer.provide_merge(message_storage.layer_memory))
        .pipe(fx.layer.provide(test_config))
    )


def series(registry: dict[Any, Any], metric_id: str) -> list[tuple[Any, Any]]:
    """``(attributes, state)`` of every series of ``metric_id``, sorted by
    attributes, as Effect's tests read ``Metric.snapshotUnsafe``."""
    snapshots = metric.snapshot_unsafe(Context.make(metric.MetricRegistry, registry))
    found = [(dict(s.attributes or {}), s.state) for s in snapshots if s.id == metric_id]
    return sorted(found, key=lambda pair: sorted(pair[0].items()))


@fx.fn
def save_get_user_request(entity_id: str, id: int):
    """Saves a persisted ``GetUser`` request straight to storage, bypassing
    the client, so the storage loop learns about it only from its next
    poll."""
    storage = yield from MessageStorage()
    service = yield from sharding.Sharding()
    rpc = TestEntity.rpcs["GetUser"]
    entity = EntityId(entity_id)
    request_id = yield from service.get_snowflake
    yield from storage.save_request(
        OutgoingRequest(
            envelope=make_request(
                request_id=request_id,
                address=EntityAddress(
                    shard_id=service.get_shard_id(entity, "default"),
                    entity_type=TestEntity.type,
                    entity_id=entity,
                ),
                tag="GetUser",
                payload={"id": id},
            ),
            annotations=rpc.annotations,
            context=Context.empty(),
            rpc=rpc,
            last_received_reply=None,
            respond=lambda _: fx.void,
        )
    )


# --- a transactional memory storage ------------------------------------------------------------

type TransactionWrap = Callable[[fx.Effect[Any, Any, Any], int], fx.Effect[Any, Any, Any]]
"""Runs around each transaction of a ``RollbackEncoded``, given its 1-based attempt."""


class RollbackEncoded(MemoryEncoded):
    """Memory storage that discards replies saved inside a failed
    transaction, like a SQL rollback."""

    def __init__(self, clock: ClockService, wrap: TransactionWrap) -> None:
        super().__init__(clock)
        self._wrap = wrap
        self._attempts = 0
        self._saved: list[Snowflake] = []

    def with_transaction[A, E, R](self, effect: fx.Effect[A, E, R], /) -> fx.Effect[A, E, R]:
        def attempt() -> fx.Effect[A, E, R]:
            self._attempts += 1
            return self._wrap(super(RollbackEncoded, self).with_transaction(effect), self._attempts)

        def settle(exit: Exit.Exit[A, E]) -> fx.Effect[None]:
            rolled_back, self._saved = self._saved, []
            if isinstance(exit, Exit.Success):
                return fx.void
            return fx.for_each(rolled_back, lambda id_: self.clear_replies(id_).or_die()).as_void()

        return fx.suspend(attempt).on_exit(settle)

    def save_reply(self, reply: ReplyEncoded, /) -> fx.Effect[None, Any]:
        def save(in_transaction: bool) -> fx.Effect[None, Any]:
            if in_transaction:
                self._saved.append(Snowflake(int(reply["requestId"])))
            return super(RollbackEncoded, self).save_reply(reply)

        return MemoryTransaction().flat_map(save)


def rollback_memory_storage(
    wrap: TransactionWrap,
) -> fx.Layer[MessageStorage | MemoryDriver]:
    """Effect's ``RollbackMemoryStorage``, with its driver."""

    @fx.gen
    def make():
        encoded = RollbackEncoded((yield from Clock()), wrap)
        return MemoryDriverService((yield from make_encoded(encoded)), encoded)

    driver = fx.layer.effect(MemoryDriver, make).pipe(fx.layer.provide(snowflake.layer_generator))
    storage = fx.layer.effect(MessageStorage, MemoryDriver().map(lambda found: found.storage))
    return storage.pipe(fx.layer.provide_merge(driver))
