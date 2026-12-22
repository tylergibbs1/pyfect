"""Ports of the "Sharding active teardowns" cases of Effect's
``test/cluster/Sharding.test.ts``. Each test's docstring is the Effect test
title. "swallows persisted interrupts when the caller's shard is released"
releases the shard through Effect's ``FailoverStorage`` and lives in
``test_sharding_failover``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pyfect as fx
from pyfect import testing
from pyfect.clock import ClockService, current_time_millis
from pyfect.cluster import (
    message_storage,
    runner_health,
    runner_storage,
    runners,
    sharding,
    sharding_config,
)
from pyfect.cluster.cluster_schema import Persisted
from pyfect.cluster.entity import Entity
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.entity_id import EntityId
from pyfect.cluster.entity_type import EntityType
from pyfect.cluster.message_storage import MemoryDriver, MemoryDriverService
from pyfect.cluster.runner_address import RunnerAddress
from pyfect.cluster.runner_storage import RunnerStorage, RunnerStorageService
from pyfect.deferred import Deferred
from pyfect.duration import Duration, days, millis
from pyfect.exit import Failure, Success
from pyfect.latch import Latch
from pyfect.layer import Layer
from pyfect.rpc import make as make_rpc
from pyfect.scheduler import MaxOpsBeforeYield
from pyfect.scope import CloseableScope

from . import _cluster_entities as entities
from ._cluster_entities import TestEntity, test_entity_no_state, test_entity_state_layer
from ._sharding_fixtures import active_teardowns, make_config, patched, test_sharding, unregistered

EntityState = entities.TestEntityState


class ActiveTeardownCaller(Entity, type="ActiveTeardownCaller"):
    arm = make_rpc("Arm").annotate(Persisted, False)
    cancel = make_rpc("Cancel").annotate(Persisted, False)


@fx.gen
def _build_active_teardown_caller():
    receiver = yield from TestEntity.client()
    request = yield from receiver("nested-target").never().fork_scoped()
    c = ActiveTeardownCaller
    return (
        c.handlers()
        .handle(c.arm)(lambda _: fx.void)
        .handle(c.cancel)(lambda _: request.interrupt().as_void())
    )


active_teardown_caller_layer = ActiveTeardownCaller.to_layer_effect(_build_active_teardown_caller)


_teardown_entities = fx.layer.merge(active_teardown_caller_layer, test_entity_no_state)


def _active_teardown_sharding(
    storage: Layer[RunnerStorage] = runner_storage.layer_memory,
    entity_layer: Layer[Any, Any, Any] = _teardown_entities,
    **changes: Any,
) -> Layer[Any]:
    return (
        entity_layer.pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(storage))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide_merge(test_entity_state_layer))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide_merge(message_storage.layer_memory))
        .pipe(fx.layer.provide(make_config(**changes)))
    )


class ReapStormEntity(Entity, type="ReapStormEntity"):
    ping = make_rpc("Ping")


reap_storm_sharding = (
    ReapStormEntity.to_layer(
        ReapStormEntity.handlers().handle(ReapStormEntity.ping)(lambda _: fx.void)
    )
    .pipe(fx.layer.provide_merge(sharding.layer))
    .pipe(fx.layer.provide(runner_storage.layer_memory))
    .pipe(fx.layer.provide(runner_health.layer_noop))
    .pipe(fx.layer.provide(runners.layer_noop))
    .pipe(fx.layer.provide_merge(message_storage.layer_memory))
    .pipe(
        fx.layer.provide(
            make_config(entity_max_idle_time=millis(1), entity_termination_timeout=millis(0))
        )
    )
)


def _journal_interrupts(driver: MemoryDriverService) -> int:
    return len([e for e in driver.encoded.journal if e["_tag"] == "Interrupt"])


def _wait_for_idle_reap(service: sharding.ShardingService, remaining: int) -> fx.Effect[None]:
    @fx.gen
    def run():
        for _ in range(12):
            if (yield from service.active_entity_count) <= remaining:
                return
            yield from testing.adjust("5 seconds")
        assert (yield from service.active_entity_count) <= remaining

    return run


def _address(service: sharding.ShardingService, entity_type: str, id_: str) -> EntityAddress:
    entity_id = EntityId(id_)
    return EntityAddress(
        shard_id=service.get_shard_id(entity_id, "default"),
        entity_type=EntityType(entity_type),
        entity_id=entity_id,
    )


@testing.effect
def test_swallows_persisted_interrupts_from_an_idle_reaped_nested_proxy_call():
    """swallows persisted interrupts from an idle-reaped nested proxy call"""

    @fx.gen
    def body():
        yield from testing.adjust("1 millis")
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        service = yield from sharding.Sharding()
        caller = (yield from ActiveTeardownCaller.client())("1")
        yield from caller.arm()
        yield from testing.adjust("1 millis")
        assert state.envelopes.size_unsafe() == 1
        assert _journal_interrupts(driver) == 0

        yield from _wait_for_idle_reap(service, 1)
        assert state.envelopes.size_unsafe() == 1
        assert state.interrupts.size_unsafe() == 0
        assert _journal_interrupts(driver) == 0

    yield from body.pipe(fx.provide(_active_teardown_sharding(entity_max_idle_time=millis(1))))


@testing.effect
def test_treats_node_shutdown_interrupts_as_transient_via_is_shutdown():
    """treats node shutdown interrupts as transient via isShutdown"""
    seen: dict[str, Any] = {}

    @fx.gen
    def body():
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        seen["driver"] = driver
        yield from testing.adjust("1 millis")
        yield from (yield from ActiveTeardownCaller.client())("1").arm()
        yield from testing.adjust("1 millis")
        assert state.envelopes.size_unsafe() == 1

    yield from body.pipe(fx.provide(_active_teardown_sharding()))
    driver: MemoryDriverService = seen["driver"]
    assert _journal_interrupts(driver) == 0
    assert len(driver.encoded.journal) == 1


@testing.effect
def test_forwards_replayed_storage_interrupts_that_have_no_local_provenance():
    """forwards replayed storage interrupts that have no local provenance"""

    @fx.gen
    def body():
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        service = yield from sharding.Sharding()
        make_client = yield from TestEntity.client()
        yield from testing.adjust("1 millis")
        client = make_client("1")
        yield from client.never().fork(start_immediately=True)
        yield from testing.adjust("1 millis")
        assert state.envelopes.size_unsafe() == 1

        request: Any = driver.encoded.journal[0]
        assert request["_tag"] == "Request"
        interrupt: Any = {
            "id": str((yield from service.get_snowflake)),
            "_tag": "Interrupt",
            "requestId": request["requestId"],
            "address": request["address"],
        }
        yield from driver.encoded.save_envelope(interrupt, None, None)

        yield from testing.adjust("5 seconds")
        assert state.interrupts.size_unsafe() == 1
        assert _journal_interrupts(driver) == 1

    yield from body.pipe(fx.provide(test_sharding))


@testing.effect
def test_forwards_an_explicit_child_cancellation_while_another_sharding_instance_shuts_down():
    """forwards explicit child cancellation while another Sharding instance shuts down
    (Effect-TS/effect#11968)"""
    unregistering, release = Latch(), Latch()

    def hold_unregister(storage: RunnerStorageService) -> RunnerStorageService:
        def unregister(address: RunnerAddress) -> fx.Effect[None, Any]:
            held = unregistering.open().and_then(release.wait())
            return held.and_then(storage.unregister(address))

        return patched(storage, unregister=unregister)

    held_storage = fx.layer.effect(RunnerStorage, RunnerStorage().map(hold_unregister)).pipe(
        fx.layer.provide(runner_storage.layer_memory)
    )

    @fx.gen
    def body():
        state = yield from EntityState()
        yield from testing.adjust("1 millis")
        caller = (yield from ActiveTeardownCaller.client())("1")
        yield from caller.arm()
        yield from state.envelopes.take()

        # Hold the other instance in teardown for the same caller type.
        scope = CloseableScope()
        other = yield from fx.layer.fresh(
            _active_teardown_sharding(held_storage, active_teardown_caller_layer)
        ).build_with_scope(scope)
        yield from ActiveTeardownCaller.client().pipe(fx.provide(other))
        shutdown = yield from scope.close(Success(None)).fork()
        yield from unregistering.wait()
        yield from caller.cancel().ensuring(release.open())
        yield from shutdown.join()

        yield from testing.adjust("1 millis")
        assert _journal_interrupts((yield from MemoryDriver())) == 1
        assert state.interrupts.size_unsafe() == 1

    yield from body.pipe(fx.provide(_active_teardown_sharding()))


@testing.effect
def test_swallows_persisted_interrupts_of_a_torn_down_entity_made_through_another_instance():
    """pyfect: an entity's teardown is its own runner's, also when the entity calls through
    the client of another ``Sharding`` instance in the process."""

    @fx.gen
    def body():
        # The entity's receiver runs on this instance.
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        receivers = yield from fx.context()

        @fx.gen
        def build():
            client = yield from TestEntity.client().pipe(fx.provide(receivers))
            yield from client("nested-target").never().fork_scoped()
            return ReapStormEntity.handlers().handle(ReapStormEntity.ping)(lambda _: fx.void)

        @fx.gen
        def calling():
            yield from testing.adjust("1 millis")
            service = yield from sharding.Sharding()
            yield from (yield from ReapStormEntity.client())("1").ping()
            yield from state.envelopes.take()
            yield from _wait_for_idle_reap(service, 0)

        callers = ReapStormEntity.to_layer_effect(build).pipe(
            fx.layer.provide_merge(unregistered(entity_max_idle_time=millis(1)))
        )
        yield from calling.pipe(fx.provide(fx.layer.fresh(callers)))
        assert _journal_interrupts(driver) == 0
        assert state.interrupts.size_unsafe() == 0

    yield from body.pipe(fx.provide(test_sharding))


@testing.effect
def test_forwards_interrupts_from_an_external_same_node_caller():
    """forwards interrupts from an external same-node caller"""

    @fx.gen
    def body():
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        make_client = yield from TestEntity.client()
        yield from testing.adjust("1 millis")
        client = make_client("1")
        fiber = yield from client.never().fork(start_immediately=True)
        yield from testing.adjust("1 millis")
        yield from fiber.interrupt()
        yield from testing.adjust("1 millis")
        assert _journal_interrupts(driver) == 1
        assert state.interrupts.size_unsafe() == 1

    yield from body.pipe(fx.provide(test_sharding))


@testing.effect
def test_forwards_interrupts_from_an_external_same_node_caller_during_entity_teardown():
    """forwards interrupts from an external same-node caller during entity teardown"""

    @fx.gen
    def body():
        driver = yield from MemoryDriver()
        state = yield from EntityState()
        service = yield from sharding.Sharding()
        make_client = yield from TestEntity.client()
        yield from testing.adjust("1 millis")
        client = make_client("external-teardown")
        address = _address(service, TestEntity.type, "external-teardown")

        fiber = yield from client.never().fork(start_immediately=True)
        yield from testing.adjust("1 millis")
        teardowns = active_teardowns(service)
        teardowns.acquire_entity(address)
        yield from fiber.interrupt().ensuring(fx.sync(lambda: teardowns.release_entity(address)))
        yield from testing.adjust("1 millis")
        assert _journal_interrupts(driver) == 1
        assert state.interrupts.size_unsafe() == 1

    yield from body.pipe(fx.provide(test_sharding))


@testing.effect
def test_returns_registry_size_to_baseline_after_entity_reap_storms():
    """returns registry size to baseline after entity reap storms"""

    @fx.gen
    def body():
        yield from testing.adjust("1 millis")
        service = yield from sharding.Sharding()
        teardowns = active_teardowns(service)
        make_client = yield from ReapStormEntity.client()

        @fx.fn
        def storm(offset: int):
            for i in range(20):
                yield from make_client(str(offset + i)).ping()
            assert (yield from service.active_entity_count) == 20
            yield from _wait_for_idle_reap(service, 0)
            assert (yield from service.active_entity_count) == 0
            for i in range(20):
                assert not teardowns.is_active(
                    _address(service, "ReapStormEntity", str(offset + i))
                )

        yield from storm(0)
        yield from storm(100)

    yield from body.pipe(fx.provide(reap_storm_sharding))


class ReaperProbe(Entity, type="ReaperProbe"):
    ping = make_rpc("Ping").annotate(Persisted, False)
    hold = make_rpc("Hold").annotate(Persisted, False)


def _reaper_probe_sharding(gate: Deferred[None]) -> Layer[Any]:
    handlers = (
        ReaperProbe.handlers()
        .handle(ReaperProbe.ping)(lambda _: fx.void)
        .handle(ReaperProbe.hold)(lambda _: gate.wait())
    )
    return (
        ReaperProbe.to_layer(handlers, max_idle_time="1 second")
        .pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide(message_storage.layer_memory))
        .pipe(
            fx.layer.provide(
                sharding_config.layer(
                    replace(sharding_config.DEFAULTS, entity_termination_timeout=millis(0))
                )
            )
        )
    )


@fx.fn
def send_as_reaper_wakes(budget: int, delay: int = 0):
    """Makes the entity idle, then sends ``Hold`` as the reaper wakes on its
    5 second tick, ``delay`` yields after the clock reaches it."""
    gate = Deferred[None]()

    @fx.gen
    def body():
        yield from testing.adjust("1 millis")
        reap_at = (yield from current_time_millis()) + 5000
        probe = (yield from ReaperProbe.client())("1")
        yield from probe.ping()

        @fx.gen
        def hold():
            while (yield from current_time_millis()) < reap_at:
                yield from fx.yield_now()
            for _ in range(delay):
                yield from fx.yield_now()
            return (yield from probe.hold())

        held = yield from hold.exit().fork(start_immediately=True)
        yield from testing.adjust(millis(reap_at - (yield from current_time_millis())))
        yield from gate.succeed(None)
        return (yield from held.join())

    return (
        yield from body.pipe(fx.provide(_reaper_probe_sharding(gate))).pipe(
            fx.provide_service(MaxOpsBeforeYield, budget)
        )
    )


@testing.effect
def test_completes_a_request_sent_as_the_idle_reaper_wakes_at_every_interleaving():
    """completes a request sent as the idle reaper wakes at every interleaving"""

    @fx.gen
    def body():
        failures: list[tuple[int, str]] = []
        # Each budget shifts where the sender and the reaper interleave.
        for budget in range(16, 48):
            exit_ = yield from send_as_reaper_wakes(budget)
            if isinstance(exit_, Failure):
                failures.append((budget, str(exit_)))
        assert failures == []

    yield from body


class _CountingClock:
    """The test clock, counting the sleeps scheduled on it."""

    def __init__(self, clock: ClockService) -> None:
        self.clock = clock
        self.sleeps = 0

    def current_time_millis_unsafe(self) -> float:
        return self.clock.current_time_millis_unsafe()

    def monotonic_unsafe(self) -> float:
        return self.clock.monotonic_unsafe()

    def now_nanos_unsafe(self) -> int:
        return self.clock.now_nanos_unsafe()

    def monotonic_nanos_unsafe(self) -> int:
        return self.clock.monotonic_nanos_unsafe()

    def sleep(self, duration: Duration, /) -> fx.Effect[None]:
        def run() -> fx.Effect[None]:
            self.sleeps += 1
            return self.clock.sleep(duration)

        return fx.suspend(run)


@testing.effect
def test_does_not_schedule_reaper_sleeps_while_idle_and_resumes_eviction_when_an_entity_activates():
    """does not schedule reaper sleeps while idle and resumes eviction when an entity activates"""

    @fx.gen
    def body():
        clock = yield from fx.Clock()
        assert isinstance(clock, testing.TestClock)
        counting = _CountingClock(clock)
        reap_storm = ReapStormEntity.to_layer(
            ReapStormEntity.handlers().handle(ReapStormEntity.ping)(lambda _: fx.void),
            max_idle_time="10 seconds",
        ).pipe(
            fx.layer.provide_merge(
                unregistered(
                    shards_per_group=1,
                    shard_lock_refresh_interval=days(365),
                    shard_lock_expiration=days(365),
                    entity_message_poll_interval=days(365),
                    refresh_assignments_interval=days(365),
                    runner_health_check_interval=days(365),
                )
            )
        )

        @fx.gen
        def run():
            yield from clock.adjust("1 millis")
            service = yield from sharding.Sharding()
            make_client = yield from ReapStormEntity.client()

            yield from make_client("1").ping()
            assert (yield from service.active_entity_count) == 1
            yield from clock.adjust("1 minute")
            assert (yield from service.active_entity_count) == 0

            counting.sleeps = 0
            yield from clock.adjust("1 day")
            assert counting.sleeps == 0

            yield from make_client("2").ping()
            assert (yield from service.active_entity_count) == 1
            yield from clock.adjust("1 minute")
            assert (yield from service.active_entity_count) == 0

        yield from run.pipe(fx.provide(reap_storm)).pipe(fx.provide_service(fx.Clock, counting))

    yield from body
