"""Ports of the replay retention cases (Effect #10913) of Effect's
``test/workflow/WorkflowEngine.test.ts`` and
``test/cluster/ClusterWorkflowEngine.test.ts``."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import gc
import weakref
from collections.abc import Generator
from typing import Any

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.cluster.sharding import Sharding
from pyfect.duration import millis
from pyfect.scope import CloseableScope, Scope
from pyfect.workflow import (
    Complete,
    Suspended,
    activity,
    durable_deferred,
    workflow,
    workflow_engine,
)
from pyfect.workflow.workflow_engine import WorkflowInstance, WorkflowInstanceService

from . import _cluster_workflows as W
from ._cluster_workflows import advance_until


def _settle(wf: Any, execution_id: str, tag: Any, *, cluster: bool) -> Generator[Any, Any, Any]:
    if cluster:
        return (yield from W.poll_until(wf, execution_id, tag))
    poll: fx.Effect[Any, Any, Any] = wf.poll(execution_id)
    result = yield from poll
    for _ in range(1000):
        if isinstance(result, tag):
            break
        yield from fx.yield_now()
        result = yield from poll
    assert isinstance(result, tag)
    return result


@testing.effect
def test_layer_memory_releases_what_suspended_replays_no_longer_need():
    """layerMemory releases empty scopes, superseded instances, and wait sets across suspended replays"""  # noqa: E501
    yield from _releases_what_replays_no_longer_need(cluster=False)


@testing.effect
def test_releases_what_suspended_replays_no_longer_need():
    """releases empty scopes, superseded instances, and wait sets across suspended replays"""
    yield from _releases_what_replays_no_longer_need(cluster=True)


def _releases_what_replays_no_longer_need(*, cluster: bool) -> Generator[Any, Any]:
    gates = [durable_deferred.make(f"Retention/{name}") for name in ("First", "Second")]
    wf = workflow.make("Retention", payload=W.EMPTY, idempotency_key=lambda _: "one")
    runs = [0]
    first: list[weakref.ref[WorkflowInstanceService]] = []
    first_awaits: list[dict[str, int]] = []
    execution_scopes: list[CloseableScope | None] = []

    def handler(_: Any, __: str):
        @fx.gen
        def body():
            runs[0] += 1
            instance = yield from WorkflowInstance()
            if runs[0] == 1:
                first.append(weakref.ref(instance))
                first_awaits.append(instance.awaited_deferreds)
            execution_scopes.append(instance.scope._parent)
            del instance
            for gate in gates:
                yield from gate.wait()

        return body

    engine: Any = W.make_test_workflow_engine() if cluster else workflow_engine.layer_memory

    @fx.gen
    def program():
        execution_id = yield from wf.execute({}, discard=True)
        yield from _settle(wf, execution_id, Suspended, cluster=cluster)
        assert len(first_awaits[0]) == 1

        def complete(gate: Any) -> Any:
            token = gate.token_from_execution_id(workflow=wf, execution_id=execution_id)
            return gate.succeed(token=token, value=None)

        yield from complete(gates[0])
        for _ in range(2000):
            if runs[0] >= 2:
                break
            if cluster:
                yield from (yield from Sharding()).poll_storage
                yield from testing.adjust("1 millis")
            else:
                yield from fx.yield_now()
        assert runs[0] == 2
        yield from _settle(wf, execution_id, Suspended, cluster=cluster)

        # First, so the old cluster engine fails here: it kept every run's instance.
        gc.collect()
        assert first[0]() is None
        # Separate: something else, such as a finalizer, may still hold the wait set.
        assert first_awaits[0] == {}
        # Both runs registered nothing, so they share one scope.
        execution_scope = execution_scopes[1]
        assert execution_scope is not None
        assert execution_scope.finalizer_count == 1

        yield from complete(gates[1])
        result = yield from _settle(wf, execution_id, Complete, cluster=cluster)
        assert result == Complete(fx.Success(None))

    yield from program.pipe(fx.provide(wf.to_layer(handler).pipe(fx.layer.provide_merge(engine))))


@testing.effect
def test_skips_durable_finalizers_on_a_shared_scope_during_owner_handoff():
    """skips durable finalizers and compensations on a shared scope during owner handoff"""
    gate = durable_deferred.make("AbandonedSharedScope/Gate")
    wf = workflow.make("AbandonedSharedScope", payload=W.EMPTY, idempotency_key=lambda _: "one")
    started = yield from fx.Latch.make()
    release = yield from fx.Latch.make()
    slow = activity.make(name="slow", execute=started.open().and_then(release.wait()))
    after = activity.make(name="after", execute=fx.void)
    saved: list[WorkflowInstanceService] = []
    cleanup: list[str] = []

    def handler(_: Any, __: str):
        @fx.gen
        def body():
            instance = yield from WorkflowInstance()
            if not saved:
                saved.append(instance)
            yield from gate.wait()
            yield from slow
            yield from after

        return body

    def record(name: str) -> fx.Effect[None]:
        return fx.sync(lambda: cleanup.append(name))

    layer = wf.to_layer(handler).pipe(
        fx.layer.provide_merge(
            W.make_test_workflow_engine(
                config_overrides={"entity_termination_timeout": millis(60_000)}
            )
        )
    )
    scope = CloseableScope()
    context = yield from layer.build_with_scope(scope)

    @fx.gen
    def start():
        execution_id = yield from wf.execute({}, discard=True)
        yield from W.poll_until(wf, execution_id, Suspended)
        yield from gate.succeed(
            token=gate.token_from_execution_id(workflow=wf, execution_id=execution_id), value=None
        )
        yield from advance_until(started.is_open, "run 2 slow activity must start")

    yield from start.pipe(fx.provide(context))

    @fx.gen
    def register():
        yield from saved[0].scope.add_finalizer(lambda _: record("local"))
        yield from workflow.add_finalizer(lambda _: record("durable"))
        yield from workflow.with_compensation(fx.void, lambda _, __: record("comp"))

    yield from register.pipe(fx.provide_service(WorkflowInstance, saved[0])).pipe(
        fx.provide_service(Scope, saved[0].scope)
    )

    shutdown = yield from scope.close(fx.Success(None)).fork(start_immediately=True)
    for _ in range(100):
        yield from testing.adjust("10 millis")
    yield from release.open()
    for _ in range(100):
        yield from testing.adjust("10 millis")
    yield from testing.adjust("1 minute")
    yield from shutdown.join()
    assert cleanup == ["local"]


@testing.effect
def test_a_held_race_settles_after_its_runs_waits_were_cleared():
    """Not an Effect title: a replay clears the waits of the run it supersedes, so a race that
    a fiber outliving that run settles later finds none to release. JavaScript's ``get`` gives
    ``undefined`` there; a Python lookup raised ``KeyError``."""
    gate = durable_deferred.make("Cleared/Gate")
    wf = workflow.make("Cleared", payload=W.EMPTY, idempotency_key=lambda _: "one")
    won = yield from fx.Latch.make()
    instances: list[WorkflowInstanceService] = []

    def handler(_: Any, __: str):
        @fx.gen
        def body():
            instance = yield from WorkflowInstance()
            instances.append(instance)
            fiber = yield from durable_deferred.race_all(
                name="race",
                success=fx.schema.Null,
                error=fx.schema.Never,
                effects=[gate.wait(), won.wait().as_(None)],
            ).fork(start_immediately=True)
            for _ in range(20):
                yield from fx.yield_now()
            instance.awaited_deferreds.clear()
            yield from won.open()
            yield from fiber.join()

        return body

    @fx.gen
    def program():
        assert (yield from wf.execute({})) is None
        assert instances[0].awaited_deferreds == {}

    yield from program.pipe(
        fx.provide(wf.to_layer(handler).pipe(fx.layer.provide_merge(workflow_engine.layer_memory)))
    )


@pytest.mark.parametrize("cluster", [False, True], ids=["memory", "cluster"])
@testing.effect
def test_a_late_registration_on_an_earlier_run_sees_the_final_runs_failure(cluster: bool):
    """(pyfect) Runs that registered nothing share a scope (Effect #10913), so a finalizer or
    compensation registered late through an earlier run's instance sees the final exit."""
    gate = durable_deferred.make("LateRegistration/Gate")
    wf = workflow.make(
        "LateRegistration",
        payload=W.EMPTY,
        error=fx.schema.String,
        idempotency_key=lambda _: "one",
    )
    saved: list[WorkflowInstanceService] = []
    seen: list[str] = []

    def record(text: str) -> fx.Effect[None]:
        return fx.sync(lambda: seen.append(text))

    def handler(_: Any, __: str):
        @fx.gen
        def body():
            instance = yield from WorkflowInstance()
            if not saved:
                saved.append(instance)
            yield from gate.wait()

            @fx.gen
            def register():
                yield from workflow.add_finalizer(lambda ex: record(type(ex).__name__))
                yield from workflow.with_compensation(fx.void, lambda _, __: record("comp"))

            yield from register.pipe(fx.provide_service(WorkflowInstance, saved[0])).pipe(
                fx.provide_service(Scope, saved[0].scope)
            )
            return (yield from fx.fail("boom"))

        return body

    engine: Any = W.make_test_workflow_engine() if cluster else workflow_engine.layer_memory

    @fx.gen
    def program():
        execution_id = yield from wf.execute({}, discard=True)
        yield from _settle(wf, execution_id, Suspended, cluster=cluster)
        token = gate.token_from_execution_id(workflow=wf, execution_id=execution_id)
        yield from gate.succeed(token=token, value=None)
        yield from _settle(wf, execution_id, Complete, cluster=cluster)
        for _ in range(20):
            if seen:
                break
            yield from testing.adjust("1 millis")
        assert seen == ["comp", "Failure"]

    yield from program.pipe(fx.provide(wf.to_layer(handler).pipe(fx.layer.provide_merge(engine))))
