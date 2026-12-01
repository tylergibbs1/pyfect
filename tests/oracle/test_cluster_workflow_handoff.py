"""Ports of the shard rebalance cases of Effect's
``test/cluster/ClusterWorkflowEngine.test.ts`` (Effect #10908)."""

from __future__ import annotations

import copy
from collections.abc import Generator
from typing import Any

import pytest

import pyfect as fx
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import runner, runner_address, runner_storage, shard_id
from pyfect.cluster.cluster_workflow_engine._entities import ParentPayload, ParentRpc
from pyfect.cluster.entity import Entity
from pyfect.cluster.runner_storage import RunnerStorage
from pyfect.cluster.sharding import Sharding
from pyfect.cluster.sharding import layer as sharding_layer_of
from pyfect.duration import millis
from pyfect.workflow import Complete, Suspended, activity, durable_deferred, workflow

from . import _cluster_workflows as W
from ._cluster_workflows import advance_until, poll_until


def _is_queued(envelope: Any) -> bool:
    if getattr(envelope, "tag", None) != "activity":
        return False
    payload: Any = envelope.payload
    return getattr(payload, "name", None) == "queued" or payload == {
        "name": "queued",
        "attempt": 1,
        "withTransaction": False,
    }


class _Rebalance:
    """A runner storage that moves the shards to another runner while
    ``assign_self`` is false, and a message storage whose reads leave out the
    ``queued`` activity while ``hide_queued``."""

    def __init__(self, *, hide_queued: bool) -> None:
        self.assign_self = True
        self.hide_queued = hide_queued
        self.releases: list[Any] = []
        self.queued_saves = 0

    def runners(self) -> fx.Layer[Any, Any, Any]:
        other = runner.make(
            address=runner_address.make("localhost", 9999), groups=("default",), weight=1
        )

        def assigned(runners: list[Any]) -> list[Any]:
            if self.assign_self:
                return runners
            return [*((r, False) for r, _ in runners), (other, True)]

        def release(_: Any, shard: Any) -> fx.Effect[None]:
            return fx.sync(lambda: self.releases.append(shard))

        def release_many(_: Any, shards: Any) -> fx.Effect[None]:
            return fx.sync(lambda: self.releases.extend(shards))

        def wrap(storage: Any) -> Any:
            return copy.replace(
                storage,
                get_runners=storage.get_runners.map(assigned),
                release=release,
                release_many=release_many,
            )

        return fx.layer.effect(RunnerStorage, runner_storage.make_memory().map(wrap))

    def messages(self, storage: Any) -> fx.Layer[Any, Any, Any]:
        def save_request(message: Any) -> fx.Effect[Any, Any]:
            def count() -> None:
                if _is_queued(message.envelope):
                    self.queued_saves += 1

            def counted(_: object) -> fx.Effect[None]:
                return fx.sync(count)

            return storage.save_request(message).tap(counted)

        def visible(messages: list[Any]) -> list[Any]:
            return [m for m in messages if not (self.hide_queued and _is_queued(m.envelope))]

        def unprocessed(shards: Any, **options: Any) -> fx.Effect[Any, Any]:
            return storage.unprocessed_messages(shards, **options).map(visible)

        def by_id(ids: Any) -> fx.Effect[Any, Any]:
            return storage.unprocessed_messages_by_id(ids).map(visible)

        return W.storage_layer_of(
            W.override_storage(
                storage,
                save_request=save_request,
                unprocessed_messages=unprocessed,
                unprocessed_messages_by_id=by_id,
            )
        )


def _send_queued(workflow_name: str, execution_id: str) -> Generator[Any, Any, Any]:
    """Another caller of the ``queued`` activity, waiting for its reply."""
    entity = type(
        "RecoveryEntity",
        (Entity,),
        {"activity": W.RecoveryActivityRpc},
        type=f"Workflow/{workflow_name}",
    )
    client: Any = (yield from entity.client())(execution_id)
    payload = W.RecoveryActivityPayload(name="queued", attempt=1, withTransaction=False)
    send: fx.Effect[Any, Any, Any] = client.activity(payload)
    return (yield from send.fork_scoped(start_immediately=True))


@pytest.mark.parametrize("mode", ["sequential", "queued", "pre-persisted"])
@testing.effect
def test_releases_a_rebalanced_shard_promptly_after_an_in_flight_activity_completes(  # noqa: PLR0915
    mode: str,
):
    """releases a rebalanced shard promptly after an in-flight activity completes (${mode})"""
    state = _Rebalance(hide_queued=mode != "sequential")
    runs = {"slow": 0, "after": 0, "queued": 0}
    storage = yield from W.make_shared_storage()
    wf = workflow.make(f"RebalanceHandoff/{mode}", payload=W.EMPTY, idempotency_key=lambda _: "one")
    started = yield from fx.Latch.make()
    release = yield from fx.Latch.make()

    def ran(name: str) -> fx.Effect[None]:
        def run() -> None:
            runs[name] += 1

        return fx.sync(run)

    slow = activity.make(
        name="slow", execute=ran("slow").and_then(started.open()).and_then(release.wait())
    )
    queued = activity.make(name="queued", success=S.String, execute=ran("queued").as_("queued"))
    after = activity.make(name="after", execute=ran("after"))

    def handler(_: Any, __: str) -> fx.Effect[None, Any, Any]:
        first: fx.Effect[Any, Any, Any] = (
            slow if mode == "sequential" else fx.all(slow, queued, concurrency="unbounded")
        )
        return first.and_then(after)

    layer = wf.to_layer(handler).pipe(
        fx.layer.provide_merge(
            W.make_test_workflow_engine(
                sharding_layer=sharding_layer_of.pipe(fx.layer.provide(state.runners())),
                storage_layer=state.messages(storage),
                config_overrides={
                    "shards_per_group": 1,
                    "available_shard_groups": ("default",),
                    "assigned_shard_groups": ("default",),
                    "entity_termination_timeout": millis(90_000),
                    "entity_message_poll_interval": millis(10),
                    "refresh_assignments_interval": millis(10),
                },
            )
        )
    )

    @fx.gen
    def body():
        sharding = yield from Sharding()
        shard = shard_id.make("default", 1)

        def owned() -> bool:
            return sharding.has_shard_id(shard)

        yield from advance_until(owned, "runner must acquire the shard", 0.01, 500)
        execution_id = yield from wf.execution_id({})
        shared: Any = None
        if mode == "pre-persisted":
            shared = yield from _send_queued(wf.tag, execution_id)
            yield from advance_until(
                lambda: state.queued_saves >= 1, "pre-persisted activity must be saved", 0.01, 500
            )

        yield from wf.execute({}, discard=True)
        expected = {"sequential": 0, "queued": 1, "pre-persisted": 2}[mode]
        yield from advance_until(
            lambda: started.is_open() and state.queued_saves >= expected,
            "in-flight activity must start",
            0.01,
            500,
        )

        state.assign_self = False
        yield from advance_until(lambda: not owned(), "runner must drop the shard", 0.01, 500)
        yield from testing.adjust("1 second")
        assert state.releases == [], "shard release must wait for the in-flight activity"

        yield from release.open()
        yield from testing.adjust("1 second")
        released = bool(state.releases)
        # A stalled release also stalls teardown, so let it time out before failing.
        if not released:
            yield from testing.adjust("90 seconds")
        assert released, "shard must be released without waiting for entity_termination_timeout"
        assert runs == {"slow": 1, "after": 0, "queued": 0}
        if shared is not None:
            assert shared.poll_unsafe() is None, "shared caller must remain waiting"

        state.assign_self = True
        state.hide_queued = False
        yield from advance_until(owned, "runner must reacquire the shard", 0.01, 500)
        assert (yield from poll_until(wf, execution_id, Complete)) == Complete(Exit.succeed(None))
        assert runs == {"slow": 1, "after": 1, "queued": 0 if mode == "sequential" else 1}
        if shared is not None:
            yield from advance_until(
                lambda: shared.poll_unsafe() is not None,
                "shared caller must receive the activity reply",
                0.01,
                500,
            )
            assert (yield from shared.join()) == Complete(Exit.succeed("queued"))

    yield from body.pipe(fx.provide(layer))


class _Wakes:
    """A message storage that records the executions whose ``resume`` was saved, and holds
    the listing of a child's parents, once read, until ``release`` opens."""

    def __init__(self, storage: Any, listed: fx.Latch, release: fx.Latch) -> None:
        self.storage = storage
        self.listed = listed
        self.release = release
        self.resumed: list[str] = []

    def layer(self) -> fx.Layer[Any, Any, Any]:
        def save_request(message: Any) -> fx.Effect[Any, Any]:
            if message.envelope.tag == "resume":
                self.resumed.append(str(message.envelope.address.entity_id))
            return self.storage.save_request(message)

        def requests_for_address(**options: Any) -> fx.Effect[Any, Any]:
            found: fx.Effect[Any, Any] = self.storage.requests_for_address(**options)
            held = self.listed.open().and_then(self.release.wait())
            return found.flat_map(held.as_)

        return W.storage_layer_of(
            W.override_storage(
                self.storage, save_request=save_request, requests_for_address=requests_for_address
            )
        )


def _register_parent(child: Any, child_id: str, parent: Any, parent_id: str) -> Any:
    @fx.gen
    def body():
        entity = type("ParentEntity", (Entity,), {"parent": ParentRpc}, type=f"Workflow/{child}")
        client: Any = (yield from entity.client())(child_id)
        register: fx.Effect[Any, Any, Any] = client.parent.discard(
            ParentPayload(workflowName=parent, executionId=parent_id)
        )
        yield from register

    return body


@pytest.mark.parametrize("mode", ["completing", "abandoned"])
@testing.effect
def test_a_handoff_neither_loses_a_parents_wake_nor_sends_it_early(mode: str):  # noqa: PLR0915
    """Not an Effect title: Effect #10885's wakes during #10908's handoff. A child moved to
    another runner while it completes still wakes every parent, also one that registered
    after it listed them. A run the handoff abandoned wakes none: the next owner does."""
    state = _Rebalance(hide_queued=False)
    listed = yield from fx.Latch.make()
    unlist = yield from fx.Latch.make(open=mode == "abandoned")
    started = yield from fx.Latch.make()
    finish = yield from fx.Latch.make(open=mode == "completing")
    wakes = _Wakes((yield from W.make_shared_storage()), listed, unlist)
    gate = durable_deferred.make("HandoffWake/Gate")
    other = durable_deferred.make("HandoffWake/Other")
    runs = {"late": 0, "after": 0}

    def make(name: str):
        return workflow.make(
            f"HandoffWake/{name}", payload=W.ID, idempotency_key=lambda payload: payload["id"]
        )

    child, parent, late = make("Child"), make("Parent"), make("Late")
    slow = activity.make(name="slow", execute=started.open().and_then(finish.wait()))

    def count(name: str) -> fx.Effect[None]:
        return fx.sync(lambda: runs.__setitem__(name, runs[name] + 1))

    after = activity.make(name="after", execute=count("after"))

    def run_child(_: Any, __: str) -> Any:
        return gate.wait().and_then(slow).and_then(after)

    def run_parent(_: Any, __: str) -> Any:
        return child.execute({"id": "shared"})

    def run_late(_: Any, __: str) -> Any:
        return count("late").and_then(other.wait())

    engine = W.make_test_workflow_engine(
        sharding_layer=sharding_layer_of.pipe(fx.layer.provide(state.runners())),
        storage_layer=wakes.layer(),
        config_overrides={
            "shards_per_group": 1,
            "available_shard_groups": ("default",),
            "assigned_shard_groups": ("default",),
            "entity_termination_timeout": millis(90_000),
            "entity_message_poll_interval": millis(10),
            "refresh_assignments_interval": millis(10),
        },
    )
    workflows = fx.layer.merge(
        fx.layer.merge(child.to_layer(run_child), parent.to_layer(run_parent)),
        late.to_layer(run_late),
    )
    layer = workflows.pipe(fx.layer.provide_merge(engine))

    @fx.gen
    def body():
        sharding = yield from Sharding()
        shard = shard_id.make("default", 1)

        def owned() -> bool:
            return sharding.has_shard_id(shard)

        yield from advance_until(owned, "runner must acquire the shard", 0.01, 500)
        child_id = yield from child.execute({"id": "shared"}, discard=True)
        yield from poll_until(child, child_id, Suspended)
        parents: list[str] = []
        for id in ("a", "b"):
            parents.append((yield from parent.execute({"id": id}, discard=True)))
            yield from poll_until(parent, parents[-1], Suspended)
        late_id = yield from late.execute({"id": "late"}, discard=True)
        yield from poll_until(late, late_id, Suspended)

        token = gate.token_from_execution_id(workflow=child, execution_id=child_id)
        yield from gate.succeed(token=token, value=None)
        reached = listed if mode == "completing" else started
        yield from advance_until(reached.is_open, f"the child must be {mode}", 0.01, 500)
        if mode == "completing":
            register = _register_parent(child.tag, child_id, late.tag, late_id)
            yield from register.fork_scoped(start_immediately=True)
            yield from testing.adjust("100 millis")
        assert wakes.resumed == []

        state.assign_self = False
        yield from advance_until(lambda: not owned(), "runner must drop the shard", 0.01, 500)
        yield from testing.adjust("1 second")
        assert state.releases == [], "the handoff must wait for the child"
        yield from unlist.open()
        yield from finish.open()
        yield from testing.adjust("1 second")
        assert state.releases != [], "the shard must be released promptly"
        if mode == "abandoned":
            assert runs["after"] == 0
            assert wakes.resumed == [], "an abandoned run must wake no parent"

        state.assign_self = True
        yield from advance_until(owned, "runner must reacquire the shard", 0.01, 500)
        for wf, execution_id in [(child, child_id), *((parent, id) for id in parents)]:
            result = yield from poll_until(wf, execution_id, Complete)
            assert result == Complete(Exit.succeed(None))
        assert runs["after"] == 1
        assert set(parents) <= set(wakes.resumed)
        if mode == "completing":
            yield from advance_until(lambda: runs["late"] == 2, "the late parent must wake", 0.01)
            assert late_id in wakes.resumed

    def let_teardown_finish(exit: Any) -> fx.Effect[None]:
        # A failure can leave the child holding the shard, and a stalled teardown would hide it.
        if isinstance(exit, fx.Success):
            return fx.void
        return unlist.open().and_then(finish.open()).and_then(testing.adjust("90 seconds"))

    yield from body.on_exit(let_teardown_finish).pipe(fx.provide(layer))
