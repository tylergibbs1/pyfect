"""A ``WithTransaction`` entity request whose transaction ends badly still gets its result."""

from __future__ import annotations

from typing import Any

import pytest
from oracle._sharding_fixtures import (
    TransactionWrap,
    rollback_memory_storage,
    test_config,
)

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import runner_health, runner_storage, runners, sharding
from pyfect.cluster.cluster_schema import Persisted, Uninterruptible, WithTransaction
from pyfect.cluster.entity import Entity, Request
from pyfect.rpc import make as make_rpc


class PinnedEntity(Entity, type="PinnedTransaction"):
    run = (
        make_rpc("run", success=S.String)
        .annotate(Persisted, True)
        .annotate(WithTransaction, True)
        .annotate(Uninterruptible, "server")
    )


def transaction_sharding(
    entity: fx.Layer[Any, Any, Any],
    wrap: TransactionWrap = lambda transaction, _attempt: transaction,
) -> fx.Layer[Any]:
    return (
        entity.pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide_merge(rollback_memory_storage(wrap)))
        .pipe(fx.layer.provide(test_config))
    )


@fx.fn
def advance_until[A, E, R](effect: fx.Effect[A, E, R]) -> fx.Gen[A, E, R]:
    """``effect``'s result, moving the test clock until it has one."""
    fiber = yield from effect.fork()
    for _ in range(120):
        if fiber.poll_unsafe() is not None:
            return (yield from fiber.join())
        yield from testing.adjust("500 millis")
    pytest.fail("no result after a minute")


def slow_end(transaction: fx.Effect[Any, Any, Any], _attempt: int) -> fx.Effect[Any, Any, Any]:
    """The transaction ends a few turns of the scheduler later, as a database's does."""
    return transaction.on_exit(lambda _: fx.yield_now().repeat(times=5))


@testing.effect
def test_an_uninterruptible_request_runs_again_once_its_transaction_has_ended():
    """An interrupted request of an ``Uninterruptible`` RPC runs again, not while its first run
    still rolls back, when the server would drop it."""
    calls: list[None] = []

    def run(_: Request[None]) -> fx.Effect[str]:
        calls.append(None)
        return fx.interrupt() if len(calls) == 1 else fx.succeed("done")

    @fx.gen
    def body():
        client = (yield from PinnedEntity.client())("1")
        assert (yield from advance_until(client.run())) == "done"
        assert len(calls) == 2

    entity = PinnedEntity.to_layer(PinnedEntity.handlers().handle(PinnedEntity.run)(run))
    yield from body.pipe(fx.provide(transaction_sharding(entity, wrap=slow_end)))
