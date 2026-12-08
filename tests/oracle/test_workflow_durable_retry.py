"""Ports of the durable ``Activity.retry`` cases (Effect #11265) of Effect's
``test/workflow/WorkflowEngine.test.ts``."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, TypedDict

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.duration import Duration, from_input_unsafe
from pyfect.workflow import Complete, Suspended, activity, workflow, workflow_engine
from pyfect.workflow._seeded_random import Mulberry32


class _Id(TypedDict):
    id: str


def _poll_until(wf: Any, execution_id: str, tag: Any) -> Generator[Any, Any, Any]:
    poll: fx.Effect[Any, Any, Any] = wf.poll(execution_id)
    result = yield from poll
    for _ in range(1000):
        if isinstance(result, tag):
            break
        yield from fx.yield_now()
        result = yield from poll
    assert isinstance(result, tag), f"workflow must reach {tag.__name__}"
    return result


@testing.effect
def test_retries_an_activity_on_a_durable_schedule_across_suspensions():
    """layerMemory retries an activity on a durable schedule across suspensions"""
    attempts: list[tuple[int, float]] = []
    runs = 0
    wf = workflow.make(
        "WorkflowEngine/DurableRetry",
        payload=S.Struct(_Id),
        error=S.String,
        idempotency_key=lambda payload: payload["id"],
    )

    @fx.gen
    def call_external_api():
        attempt = yield from activity.CurrentAttempt()
        now = yield from fx.clock.current_time_millis()
        attempts.append((attempt, now / 60_000))
        return (yield from fx.fail("temporarily unavailable"))

    def run(_: _Id, __: str):
        nonlocal runs
        runs += 1
        made = activity.make(name="CallExternalApi", error=S.String, execute=call_external_api)
        # Recorded times keep `up_to` from restarting on replay.
        policy = fx.schedule.exponential("10 minutes").up_to(duration="25 minutes")
        return made.pipe(activity.retry(schedule=policy))

    layer = wf.to_layer(run).pipe(fx.layer.provide_merge(workflow_engine.layer_memory))

    @fx.gen
    def program():
        execution_id = yield from wf.execute({"id": "a"}, discard=True)
        result = yield from wf.poll(execution_id)
        for _ in range(60):
            if isinstance(result, Complete):
                break
            yield from testing.adjust("1 minute")
            result = yield from wf.poll(execution_id)
        assert attempts == [(1, 0), (2, 10), (3, 30)]
        assert runs == 3
        assert isinstance(result, Complete)
        exit: fx.Exit[Any, Any] = result.exit
        assert isinstance(exit, fx.Failure)
        assert exit.cause.find_error() == fx.Ok("temporarily unavailable")

    yield from program.pipe(fx.provide(layer))


@testing.effect
def test_durable_retry_replays_the_schedules_random_draws():
    """layerMemory durable retry replays the schedule's random draws"""
    setup_draws: list[float] = []
    step_draws: list[float] = []
    wf = workflow.make(
        "WorkflowEngine/DurableRetrySeeded",
        payload=S.Struct(_Id),
        error=S.String,
        idempotency_key=lambda payload: payload["id"],
    )
    ten_minutes = from_input_unsafe("10 minutes")

    def step(_now: float, _input: str) -> fx.Effect[tuple[float, Duration]]:
        def decided(draw: float) -> tuple[float, Duration]:
            step_draws.append(draw)
            return (draw, ten_minutes)

        return fx.random.next().map(decided)

    # Replay skips the activity's draw, but must preserve the step's draw.
    @fx.gen
    def make_step():
        setup_draws.append((yield from fx.random.next()))
        yield from activity.make(name="SetupDraw", success=S.Number, execute=fx.random.next())
        return step

    policy = fx.schedule.from_step(make_step)

    @fx.gen
    def call_external_api():
        if (yield from activity.CurrentAttempt()) == 1:
            return (yield from fx.fail("temporarily unavailable"))

    def run(_: _Id, __: str):
        made = activity.make(name="CallExternalApi", error=S.String, execute=call_external_api)
        return made.pipe(activity.retry(schedule=policy))

    layer = wf.to_layer(run).pipe(fx.layer.provide_merge(workflow_engine.layer_memory))

    @fx.gen
    def program():
        execution_id = yield from wf.execute({"id": "a"}, discard=True)
        yield from _poll_until(wf, execution_id, Suspended)
        yield from testing.adjust("10 minutes")
        yield from _poll_until(wf, execution_id, Complete)
        assert len(setup_draws) == 2
        assert setup_draws[0] == setup_draws[1]
        assert len(step_draws) == 2
        assert step_draws[0] == step_draws[1]

    yield from program.pipe(fx.provide(layer))


@testing.effect
def test_durable_retry_propagates_mixed_causes_like_effect_retry():
    """layerMemory durable retry propagates mixed causes like Effect.retry"""
    wf = workflow.make(
        "WorkflowEngine/DurableRetryMixedCause",
        payload=S.Struct(_Id),
        success=S.String,
        idempotency_key=lambda payload: payload["id"],
    )

    def tags(exit: fx.Exit[Any, Any]) -> str:
        if isinstance(exit, fx.Failure):
            return ",".join(type(reason).__name__ for reason in exit.cause.reasons)
        return "ok"

    def run(_: _Id, __: str):
        mixed = fx.fail_cause(fx.cause.fail("typed") + fx.cause.die("defect"))
        retried = mixed.pipe(activity.retry(name="Mixed", schedule=fx.schedule.spaced("1 minute")))
        return retried.exit().map(tags)

    layer = wf.to_layer(run).pipe(fx.layer.provide_merge(workflow_engine.layer_memory))
    result = yield from wf.execute({"id": "a"}).pipe(fx.provide(layer))
    assert result == "Die,Die"


def test_seeded_random_draws_what_effects_draws():
    """Not an Effect title: the draws of Effect's ``seededRandom`` (Mulberry32 seeded with
    ``Hash.string``) for the same seeds, from Effect 4.2.1 under node."""
    for seed, expected in (
        ("", (0.7181076975539327, 0.026964828837662935, -8545489108598783)),
        ("abc/Activity.retry/x", (0.28930563549511135, 0.10545090050436556, -3862324024705023)),
        (
            "ünï/Activity.retry/CallExternalApi/1",
            (0.134145064977929, 0.5563082492444664, 7707272113291265),
        ),
    ):
        r = Mulberry32(seed)
        assert (r.next_double_unsafe(), r.next_double_unsafe(), r.next_int_unsafe()) == expected
