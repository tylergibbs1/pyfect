"""Ports of Effect's ``Fiber.test.ts``.

Each test's docstring is the Effect test title (Effect's ``Latch.await`` is
``wait()``). Omitted, with the reason:

- "is a fiber": ``Fiber.isFiber`` is ``isinstance(x, fx.Fiber)``.
- "delivers a pending interrupt when interruptibleMask restores
  interruptibility" is ported in ``tests/oracle/test_effect_combinators.py``.
"""

from collections.abc import Callable
from typing import Any, Never

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.tracer import (
    CurrentStackFrame,
    ExternalSpan,
    InterruptorStackTrace,
    ParentSpan,
    StackFrame,
    StackTrace,
)

from ._custom_scheduler import Custom


def _interrupted(ex: fx.Exit[Any, Any] | None) -> bool:
    return isinstance(ex, fx.Failure) and ex.cause.has_interrupts


def test_run_in_closes_the_latest_registration_first_when_a_fiber_is_registered_twice():
    """runIn closes the latest registration first when a fiber is registered twice"""
    events: list[str] = []
    scope = fx.CloseableScope()

    @fx.gen
    def program():
        interrupted = fx.sync(lambda: events.append("interrupted"))
        fiber = yield from fx.never.ensuring(interrupted).fork_daemon(start_immediately=True)
        fiber.run_in(scope)
        yield from scope.add_finalizer(lambda _: fx.sync(lambda: events.append("finalizer")))
        fiber.run_in(scope)
        yield from scope.close(fx.exit.succeed(None))

    fx.run_blocking(program)
    assert events == ["interrupted", "finalizer"]


@testing.effect
def test_run_in_does_not_wait_for_the_fiber_that_closes_the_scope():
    """runIn does not wait for the fiber that closes the scope"""
    scope = fx.CloseableScope()
    fiber = yield from scope.close(fx.exit.succeed(None)).as_("closed").fork_daemon()
    fiber.run_in(scope)
    assert (yield from fiber.await_exit()) == fx.Success("closed")


@testing.effect
def test_notifies_all_observers_when_an_observer_cancels_during_exit():
    """notifies all observers when an observer cancels during exit"""
    fiber = yield from fx.never.fork_daemon()
    observed: list[int] = []

    def cancelling(_: fx.Exit[Never, Never]) -> None:
        observed.append(1)
        cancel()

    cancel = fiber.add_observer_unsafe(cancelling)
    fiber.add_observer_unsafe(lambda _: observed.append(2))
    fiber.interrupt_as_unsafe(None)
    assert observed == [1, 2]


@testing.effect
def test_stops_notifying_an_observer_once_it_is_removed():
    """stops notifying an observer once it is removed"""
    fiber = yield from fx.never.fork_daemon()
    observed: list[int] = []
    cancels = [fiber.add_observer_unsafe(lambda _, i=i: observed.append(i)) for i in range(3)]
    cancels[1]()
    cancels[1]()
    fiber.interrupt_as_unsafe(None)
    assert observed == [0, 2]


# --- joinAll --------------------------------------------------------------------------------


@testing.effect
def test_join_all_leaves_other_joins_running_when_one_is_interrupted():
    """leaves other joins running when one is interrupted"""
    latch = yield from fx.Latch.make()
    fibers = yield from fx.for_each(
        [1, 2], lambda n: latch.wait().as_(n).fork(start_immediately=True)
    )
    interrupted = yield from fx.Fiber.join_all(fibers).fork(start_immediately=True)
    kept = yield from fx.Fiber.join_all(fibers).fork(start_immediately=True)
    yield from interrupted.interrupt()
    yield from latch.open()
    assert (yield from kept.join()) == [1, 2]


@testing.effect
def test_join_all_cleans_up_observers_on_interruption():
    """cleans up observers on interruption"""
    fibers = yield from fx.for_each([0, 1], lambda _: fx.never.fork())

    def observer_counts() -> list[int]:
        return [len(f._observers) for f in fibers]  # pyright: ignore[reportPrivateUsage]

    before = observer_counts()
    join_fiber = yield from fx.Fiber.join_all(fibers).fork(start_immediately=True)
    assert observer_counts() == [count + 1 for count in before]
    yield from join_fiber.interrupt()
    assert observer_counts() == before


# --- interruptAll / interruptAllAs ----------------------------------------------------------


def _cleanup_waits_for(latch: fx.Latch, cleaned: list[bool]) -> fx.Effect[Never]:
    return fx.never.on_interrupt(latch.wait().and_then(fx.sync(lambda: cleaned.append(True))))


@pytest.mark.parametrize("wait", [fx.Fiber.await_all, fx.Fiber.join_all])
@testing.effect
def test_waiting_for_all_reads_the_fibers_once_when_the_effect_runs(
    wait: Callable[[list[fx.Fiber[Any, Any]]], fx.Effect[list[Any]]],
):
    """(pyfect) awaitAll and joinAll read their iterable once, as the effect runs, before the
    first fiber is done"""
    gate = fx.Deferred[None]()
    first = yield from gate.wait().fork()
    fibers: list[fx.Fiber[Any, Any]] = [first]
    waiting = wait(fibers)
    fibers.append((yield from fx.succeed(1).fork()))
    running = yield from waiting.fork(start_immediately=True)
    fibers.append((yield from fx.never.fork()))
    yield from gate.succeed(None)
    assert len((yield from running.join())) == 2


@testing.effect
def test_interrupt_all_awaits_fibers_passed_as_a_one_shot_iterable():
    """interruptAll awaits fibers passed as a one-shot iterable"""
    cleaned: list[bool] = []
    latch = yield from fx.Latch.make()
    fiber = yield from _cleanup_waits_for(latch, cleaned).fork(start_immediately=True)
    yield from latch.open().fork()
    yield from fx.Fiber.interrupt_all(f for f in [fiber])
    assert cleaned == [True]


@testing.effect
def test_interrupt_all_as_awaits_fibers_passed_as_a_one_shot_iterable():
    """interruptAllAs awaits fibers passed as a one-shot iterable"""
    cleaned: list[bool] = []
    latch = yield from fx.Latch.make()
    fiber = yield from _cleanup_waits_for(latch, cleaned).fork(start_immediately=True)
    yield from latch.open().fork()
    yield from fx.Fiber.interrupt_all_as((f for f in [fiber]), 0)
    assert cleaned == [True]
    exit_ = fiber.poll_unsafe()
    assert isinstance(exit_, fx.Failure) and exit_.cause.interruptors == frozenset({0})


# --- interruption delivery ------------------------------------------------------------------


@testing.effect
def test_keeps_a_finalizers_defect_when_an_interrupted_fiber_waits_for_a_child():
    """keeps a finalizer's defect when an interrupted fiber waits for a child"""
    finalizer = fx.void.fork(uninterruptible=True).and_then(fx.die("boom"))
    fiber = yield from fx.never.ensuring(finalizer).fork(start_immediately=True)
    yield from fiber.interrupt()
    ex = yield from fiber.await_exit()
    assert ex.has_interrupts
    assert ex.find_defect() == fx.Ok("boom")


@testing.effect
def test_delivers_a_synchronous_self_interrupt_instead_of_completing_to_success():
    """delivers a synchronous self-interrupt instead of completing to success"""

    def interrupt_self() -> int:
        current = fx.Fiber.get_current()
        assert current is not None
        current.interrupt_as_unsafe(None)
        return 42

    child = yield from fx.sync(interrupt_self).fork(start_immediately=True)
    assert _interrupted((yield from child.await_exit()))


@testing.effect
def test_runs_an_async_interrupt_finalizer_exactly_once_in_order():
    """runs an async interrupt finalizer exactly once, in order"""
    events: list[str] = []

    def acquire() -> fx.Effect[None]:
        current = fx.Fiber.get_current()
        assert current is not None
        current.interrupt_as_unsafe(None)
        events.append("acquired")
        return fx.void

    finalizer = (
        fx.sync(lambda: events.append("finalizer-start"))
        .and_then(fx.yield_now())
        .and_then(fx.sync(lambda: events.append("finalizer-end")))
    )

    @fx.gen
    def child_body():
        yield from fx.suspend(acquire).on_interrupt(finalizer)
        events.append("unreachable")

    child = yield from child_body.fork(start_immediately=True)
    ex = yield from child.await_exit()
    events.append("awaited")
    assert _interrupted(ex)
    assert events == ["acquired", "finalizer-start", "finalizer-end", "awaited"]


def test_does_not_lose_interruption_on_a_deferred_fiber_when_interrupt_evaluation_yields():
    """does not lose interruption on a deferred fiber when interrupt evaluation yields"""
    tasks: list[Callable[[], None]] = []
    scheduler = Custom(lambda fiber: fiber.current_op_count == 1, tasks)
    scheduler.execution_mode = "sync"
    child_ran = [False]
    children: list[fx.Fiber[None, Never]] = []

    @fx.gen
    def program():
        child = yield from fx.sync(lambda: child_ran.__setitem__(0, True)).fork()
        children.append(child)
        yield from child.interrupt()

    main = fx.run_fork(program, scheduler=scheduler)

    while tasks:
        tasks.pop(0)()

    assert not child_ran[0]
    assert _interrupted(children[0].poll_unsafe())
    assert main.poll_unsafe() == fx.exit.void


def test_get_current_is_none_outside_a_fiber():
    assert fx.Fiber.get_current() is None
    fiber = fx.run_blocking(fx.sync(fx.Fiber.get_current).fork().flat_map(lambda f: f.join()))
    assert isinstance(fiber, fx.Fiber)


@testing.effect
def test_retains_distinct_target_and_interruptor_stack_frames():
    """retains distinct target and interruptor stack frames"""
    target_frame = StackFrame("target-frame", lambda: "at target-call-site.py:1", None)
    interruptor_frame = StackFrame(
        "interruptor-frame", lambda: "at interruptor-call-site.py:2", None
    )
    target = yield from fx.never.pipe(fx.provide_service(CurrentStackFrame, target_frame)).fork(
        start_immediately=True
    )

    yield from target.interrupt().pipe(fx.provide_service(CurrentStackFrame, interruptor_frame))

    ex = yield from target.await_exit()
    assert isinstance(ex, fx.Failure)
    annotations = fx.cause.reason_annotations(ex.cause.reasons[0])
    assert annotations.get_unsafe(StackTrace) is target_frame
    assert annotations.get_unsafe(InterruptorStackTrace) is interruptor_frame
    assert "interruptor-call-site.py:2" in ex.cause.pretty()


@pytest.mark.parametrize(
    "name",
    ["await", "join", "awaitAll"],
    ids=lambda n: f"{n} cancellation does not interrupt an independently owned fiber",
)
@testing.effect
def test_cancelling_a_wait_does_not_interrupt_an_independently_owned_fiber(name: str):
    """\\x00 cancellation does not interrupt an independently owned fiber"""
    release = fx.Deferred[int]()
    observed = yield from release.wait().fork()
    wait: fx.Effect[Any]
    if name == "await":
        wait = observed.await_exit()
    elif name == "join":
        wait = observed.join()
    else:
        wait = fx.Fiber.await_all([observed])
    waiter = yield from wait.fork(start_immediately=True)
    yield from waiter.interrupt()
    ex = yield from waiter.await_exit()
    assert isinstance(ex, fx.Failure) and ex.cause.has_interrupts
    assert observed.poll_unsafe() is None
    yield from release.succeed(42)
    assert (yield from observed.await_exit()) == fx.Success(42)


# --- Effect 4.2.1 -------------------------------------------------------------------------
# Effect's ``fiber.cache`` is its fiber's private copy of a few services; these titles check
# what the fiber reads through ``get_ref``, which is what the cache serves in Effect.


def _reads(fiber: fx.Fiber[Any, Any]) -> tuple[Any, StackFrame | None, Any]:
    return (
        fiber.get_ref(ParentSpan),
        fiber.get_ref(CurrentStackFrame),
        fiber.get_ref(fx.CurrentLogLevel),
    )


def test_follows_nested_spans_and_stack_frames_then_restores_the_outer_cache():
    """follows nested spans and stack frames, then restores the outer cache"""
    read = fx.with_fiber(lambda fiber: fx.succeed(_reads(fiber)))

    @fx.fn("inner")
    def inner():
        return (yield from read)

    @fx.fn("outer")
    def outer():
        return ((yield from read), (yield from inner()), (yield from read))

    before, nested, after = fx.run_sync(
        outer().pipe(fx.provide_service(fx.CurrentLogLevel, fx.LogLevel.DEBUG))
    )
    for (span, frame, level), name in ((before, "outer"), (nested, "inner")):
        assert span.name == name
        assert frame is not None and frame.name == name
        assert level == fx.LogLevel.DEBUG
    assert after[0] is before[0]
    assert after[1] is before[1]
    assert after[2] == before[2]


def test_reads_every_cached_service_when_one_changes_together_with_a_span():
    """reads every cached service when one changes together with a span"""
    span = ExternalSpan(span_id="span", trace_id="trace")
    read = fx.with_fiber(lambda fiber: fx.succeed(_reads(fiber)))
    for context in (
        fx.Context.empty().add(fx.CurrentLogLevel, fx.LogLevel.ERROR),
        fx.Context.make(fx.CurrentLogLevel, fx.LogLevel.ERROR),
    ):
        reads = fx.run_sync(
            read.pipe(fx.set_context(context.add(ParentSpan, span))).pipe(
                fx.set_context(fx.Context.empty())
            )
        )
        assert reads[0] is span
        assert reads[2] == fx.LogLevel.ERROR
