"""Ports of the shared child cases (Effect #10885) of Effect's
``test/workflow/WorkflowEngine.test.ts`` and
``test/cluster/ClusterWorkflowEngine.test.ts``."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, TypedDict

import pytest

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.workflow import Complete, Suspended, durable_deferred, workflow, workflow_engine

from . import _cluster_workflows as W


class _Key(TypedDict):
    key: str


class _Name(TypedDict):
    name: str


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
    assert isinstance(result, tag), f"workflow must reach {tag.__name__}"
    return result


@pytest.mark.parametrize("cluster", [False, True], ids=["memory", "cluster"])
@testing.effect
def test_wakes_every_parent_awaiting_a_shared_child_workflow(cluster: bool):
    """layerMemory wakes every parent awaiting a shared child workflow
    / wakes every parent awaiting a shared child workflow"""
    gate = durable_deferred.make("SharedChild/Gate", success=S.String)
    child = workflow.make(
        "SharedChild/Child",
        payload=S.Struct(_Key),
        success=S.String,
        idempotency_key=lambda payload: payload["key"],
    )
    parent = workflow.make(
        "SharedChild/Parent",
        payload=S.Struct(_Name),
        success=S.String,
        idempotency_key=lambda payload: payload["name"],
    )

    def run_child(_: Any, __: str):
        return gate.wait()

    def run_parent(payload: _Name, _: str):
        return child.execute({"key": "shared"}).map(lambda value: f"{payload['name']}:{value}")

    engine: Any = W.make_test_workflow_engine() if cluster else workflow_engine.layer_memory
    layer = fx.layer.merge(child.to_layer(run_child), parent.to_layer(run_parent)).pipe(
        fx.layer.provide_merge(engine)
    )

    @fx.gen
    def program():
        child_id = yield from child.execute({"key": "shared"}, discard=True)
        yield from _settle(child, child_id, Suspended, cluster=cluster)
        parent_a = yield from parent.execute({"name": "A"}, discard=True)
        yield from _settle(parent, parent_a, Suspended, cluster=cluster)
        parent_b = yield from parent.execute({"name": "B"}, discard=True)
        yield from _settle(parent, parent_b, Suspended, cluster=cluster)

        token = gate.token_from_execution_id(workflow=child, execution_id=child_id)
        yield from gate.succeed(token=token, value="done")
        for wf, execution_id, value in (
            (child, child_id, "done"),
            (parent, parent_a, "A:done"),
            (parent, parent_b, "B:done"),
        ):
            result = yield from _settle(wf, execution_id, Complete, cluster=cluster)
            assert result == Complete(fx.Success(value))

    yield from program.pipe(fx.provide(layer))


@testing.effect
def test_layer_memory_wakes_the_parents_in_the_order_they_first_awaited():
    """Not an Effect title: Effect keeps the parents in a JS ``Set``, which iterates in
    insertion order and keeps a value's place when it is added again. In a Python set the
    order would follow the process's hash seed; with 12 parents, one order in 12! is right."""
    gate = durable_deferred.make("WakeOrder/Gate")
    child = workflow.make(
        "WakeOrder/Child", payload=S.Struct(_Key), idempotency_key=lambda payload: payload["key"]
    )
    parent = workflow.make(
        "WakeOrder/Parent", payload=S.Struct(_Name), idempotency_key=lambda payload: payload["name"]
    )
    started: list[str] = []

    def run_child(_: Any, __: str):
        return gate.wait()

    def run_parent(payload: _Name, _: str):
        start = fx.sync(lambda: started.append(payload["name"]))
        return start.and_then(child.execute({"key": "shared"}))

    layer = fx.layer.merge(child.to_layer(run_child), parent.to_layer(run_parent)).pipe(
        fx.layer.provide_merge(workflow_engine.layer_memory)
    )

    @fx.gen
    def program():
        child_id = yield from child.execute({"key": "shared"}, discard=True)
        yield from _settle(child, child_id, Suspended, cluster=False)
        names = [f"parent-{i}" for i in range(12)]
        ids: list[str] = []
        for name in names:
            ids.append((yield from parent.execute({"name": name}, discard=True)))
            yield from _settle(parent, ids[-1], Suspended, cluster=False)
        # Its replay awaits the child again, which must not move it to the end.
        yield from parent.resume(ids[0])
        yield from _settle(parent, ids[0], Suspended, cluster=False)
        assert started == [*names, names[0]]
        started.clear()

        token = gate.token_from_execution_id(workflow=child, execution_id=child_id)
        yield from gate.succeed(token=token, value=None)
        for id in ids:
            yield from _settle(parent, id, Complete, cluster=False)
        assert started == names

    yield from program.pipe(fx.provide(layer))
