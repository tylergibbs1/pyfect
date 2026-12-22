"""Who an interruption names and what it carries, and how fibers that are
uninterruptible, parked or not yet started take one."""

import threading
from collections.abc import Callable
from typing import Any

import pytest

import pyfect as fx
from pyfect import scope as scope_
from pyfect.cause import Interrupt, reason_annotations
from pyfect.supervisor import CurrentSupervisor
from pyfect.tracer import InterruptorStackTrace


class _Note(fx.Tag[str]):
    pass


def _interrupt(ex: fx.Exit[Any, Any]) -> Interrupt:
    assert isinstance(ex, fx.Failure)
    reasons = [r for r in ex.cause.reasons if isinstance(r, Interrupt)]
    assert len(reasons) == 1
    return reasons[0]


def _interruptor_frame(reason: Interrupt) -> str | None:
    frame = reason_annotations(reason).get_option(InterruptorStackTrace)
    return None if frame is None else frame.value.name


def _note(reason: Interrupt) -> str | None:
    note = reason_annotations(reason).get_option(_Note)
    return None if note is None else note.value


def test_children_are_interrupted_by_their_parent_with_its_frame():
    exits: list[fx.Exit[Any, Any]] = []

    @fx.fn_untraced
    def parent():
        yield from fx.never.on_exit(lambda ex: fx.sync(lambda: exits.append(ex))).fork(
            start_immediately=True
        )
        return fx.Fiber.get_current()

    @fx.gen
    def program():
        # Forked inside the span, the parent fiber runs in its frame to the end.
        fiber = yield from parent().fork().with_span("outer")
        parent_fiber = yield from fiber.join()
        assert parent_fiber is not None
        return parent_fiber.id

    parent_id = fx.run_blocking(program)
    reason = _interrupt(exits[0])
    assert reason.fiber_id == parent_id
    assert _interruptor_frame(reason) == "outer"


def test_a_failed_items_siblings_are_interrupted_by_the_caller_with_its_frame():
    exits: list[fx.Exit[Any, Any]] = []

    def item(i: int) -> fx.Effect[None, str]:
        if i == 1:
            return fx.yield_now().and_then(fx.fail("boom"))
        return fx.never.on_exit(lambda ex: fx.sync(lambda: exits.append(ex)))

    @fx.gen
    def program():
        yield from fx.for_each(range(2), item, concurrency=2).ignore().with_span("outer")
        caller = fx.Fiber.get_current()
        assert caller is not None
        return caller.id

    caller_id = fx.run_blocking(program)
    reason = _interrupt(exits[0])
    assert reason.fiber_id == caller_id
    assert _interruptor_frame(reason) == "outer"


def test_interrupt_as_names_the_given_fiber_and_adds_the_annotations():
    @fx.gen
    def program():
        notes = fx.Context.make(_Note, "why")
        plain = yield from fx.never.fork(start_immediately=True)
        yield from plain.interrupt_as(42, notes)
        in_span = yield from fx.never.fork(start_immediately=True)
        yield from in_span.interrupt_as(43, notes).with_span("interruptor")
        return (yield from plain.await_exit()), (yield from in_span.await_exit())

    plain, in_span = fx.run_blocking(program)
    assert (_interrupt(plain).fiber_id, _note(_interrupt(plain))) == (42, "why")
    assert _interruptor_frame(_interrupt(plain)) is None
    # The interrupting fiber's own frame and the given annotations, both.
    reason = _interrupt(in_span)
    assert (reason.fiber_id, _note(reason), _interruptor_frame(reason)) == (
        43,
        "why",
        "interruptor",
    )


def test_an_interrupt_from_another_thread_keeps_its_interruptor_and_annotations():
    @fx.gen
    def program():
        target = yield from fx.never.fork(start_immediately=True)
        notes = fx.Context.make(_Note, "from a thread")
        thread = threading.Thread(target=lambda: target.interrupt_as_unsafe(7, notes))
        yield from fx.sync(thread.start)
        ex = yield from target.await_exit()
        yield from fx.sync(thread.join)
        return ex

    reason = _interrupt(fx.run_blocking(program))
    assert (reason.fiber_id, _note(reason)) == (7, "from a thread")


def test_a_fiber_run_in_a_closed_scope_is_interrupted_by_itself():
    @fx.gen
    def program():
        scope = yield from scope_.make()
        yield from scope.close(fx.exit.void)
        fiber = yield from fx.never.fork(start_immediately=True)
        fiber.run_in(scope)
        return fiber.id, (yield from fiber.await_exit())

    fiber_id, ex = fx.run_blocking(program)
    assert _interrupt(ex).fiber_id == fiber_id


def test_an_uninterruptible_fiber_interrupted_before_it_starts_still_runs():
    ran: list[str] = []

    @fx.gen
    def program():
        fiber = yield from fx.sync(lambda: ran.append("body")).fork(uninterruptible=True)
        fiber.interrupt_as_unsafe(None)
        return (yield from fiber.await_exit())

    assert fx.run_blocking(program) == fx.exit.void
    assert ran == ["body"]


def test_an_uninterruptible_fiber_paused_at_a_yield_resumes_in_turn_when_interrupted():
    order: list[str] = []

    @fx.gen
    def program():
        fiber = yield from (
            fx.yield_now()
            .and_then(fx.sync(lambda: order.append("child")))
            .uninterruptible()
            .fork(start_immediately=True)
        )
        fiber.interrupt_as_unsafe(None)
        order.append("parent")
        return (yield from fiber.await_exit())

    fx.run_blocking(program)
    # Not run early by the interrupt: the child goes on when its turn comes.
    assert order == ["parent", "child"]


def test_a_fiber_that_interrupts_itself_while_parking_runs_the_canceler():
    canceled: list[str] = []

    def register(resume: Callable[[fx.Effect[int]], None]) -> fx.Effect[None]:
        fiber = fx.Fiber.get_current()
        assert fiber is not None
        fiber.interrupt_as_unsafe(fiber.id)
        return fx.sync(lambda: canceled.append("canceled"))

    ex = fx.run_blocking_exit(fx.callback(register))
    assert canceled == ["canceled"]
    assert isinstance(ex, fx.Failure)
    assert isinstance(ex.cause.reasons[0], Interrupt)


def test_a_fiber_is_interruptible_again_after_a_canceled_wait():
    after: list[str] = []

    def register(resume: Callable[[fx.Effect[int]], None]) -> fx.Effect[None]:
        return fx.void

    @fx.gen
    def child():
        yield from fx.callback(register).exit()
        # The interrupt is still pending and the fiber interruptible: it
        # stops here rather than running on.
        yield from fx.sync(lambda: after.append("after"))

    @fx.gen
    def program():
        fiber = yield from child.fork(start_immediately=True)
        yield from fiber.interrupt()
        return (yield from fiber.await_exit())

    ex = fx.run_blocking(program)
    assert isinstance(ex, fx.Failure)
    assert after == []


def _from_a_thread(f: Callable[[], object]) -> None:
    """``f`` run by another thread before this returns: a wake-up from there is queued on the
    fiber's run, not run at once."""
    thread = threading.Thread(target=f)
    thread.start()
    thread.join()


def test_an_interrupt_that_overtakes_a_queued_wake_up_names_its_interruptor():
    @fx.gen
    def program():
        queue = yield from fx.Queue[int].unbounded()
        taker = yield from queue.take().fork(start_immediately=True)
        _from_a_thread(lambda: queue.offer_unsafe(1))
        taker.interrupt_as_unsafe(7, fx.Context.make(_Note, "overtook"))
        return (yield from taker.await_exit()), (yield from queue.size())

    ex, left = fx.run_blocking(program)
    assert (_interrupt(ex).fiber_id, _note(_interrupt(ex))) == (7, "overtook")
    assert left == 1


def test_an_uninterruptible_wait_resumed_from_a_thread_finishes_before_a_later_interrupt():
    resumes: list[Callable[[fx.Effect[int]], None]] = []

    @fx.gen
    def program():
        fiber = yield from (
            fx.callback(resumes.append).uninterruptible().fork(start_immediately=True)
        )
        _from_a_thread(lambda: resumes[0](fx.succeed(1)))
        fiber.interrupt_as_unsafe(None)
        return (yield from fiber.await_exit())

    assert fx.run_blocking(program) == fx.Success(1)


def _raises() -> fx.Effect[None]:
    raise ValueError("lost")


@pytest.mark.parametrize("fails", [lambda: fx.fail("lost"), _raises], ids=["fail", "raise"])
def test_a_self_interrupt_replaces_the_failure_its_step_ends_with(
    fails: Callable[[], fx.Effect[None, str]],
):
    """Effect's ``_deferredInterrupt``: the running fiber goes on with the interrupt alone."""

    def interrupt_then_fail(_: object) -> fx.Effect[None, str]:
        fiber = fx.Fiber.get_current()
        assert fiber is not None
        fiber.interrupt_as_unsafe(7)
        return fails()

    ex = fx.run_blocking(
        fx.void.flat_map(interrupt_then_fail).fork().flat_map(lambda fiber: fiber.await_exit())
    )
    assert isinstance(ex, fx.Failure)
    assert ex.cause.has_interrupts_only
    assert _interrupt(ex).fiber_id == 7


def test_a_fiber_interrupted_at_a_yield_runs_nothing_after_it():
    ran: list[None] = []

    @fx.gen
    def program():
        fiber = yield from fx.yield_now().map(ran.append).fork(start_immediately=True)
        fiber.interrupt_as_unsafe(None)
        yield from fiber.await_exit()

    fx.run_blocking(program)
    assert ran == []


def test_a_racer_built_as_the_race_settles_is_interrupted_unstarted_by_the_racing_fiber():
    gate = fx.Deferred[int]()
    ends: list[fx.Exit[Any, Any]] = []
    ran: list[str] = []

    class SettlesOnTheSecondStart:
        def __init__(self) -> None:
            self.started = 0

        def on_start(self, fiber: fx.Fiber[Any, Any], parent: object, /) -> None:
            self.started += 1
            if self.started == 2:
                gate.done_unsafe(fx.Success(1))

        def on_end(self, fiber: fx.Fiber[Any, Any], exit: fx.Exit[Any, Any], /) -> None:
            ends.append(exit)

        def on_block(self, fiber: fx.Fiber[Any, Any], blocked_on: object, /) -> None: ...
        def on_unblock(self, fiber: fx.Fiber[Any, Any], /) -> None: ...

    @fx.gen
    def program():
        me = fx.Fiber.get_current()
        assert me is not None
        yield from (
            gate.wait()
            .race(fx.sync(lambda: ran.append("second")))
            .pipe(fx.provide_service(CurrentSupervisor, SettlesOnTheSecondStart()))
            .with_span("racing")
        )
        return me.id

    racing = fx.run_blocking(program)
    assert ends[0] == fx.Success(1)
    reason = _interrupt(ends[1])
    assert (reason.fiber_id, _interruptor_frame(reason)) == (racing, "racing")
    assert ran == []


def test_a_concurrent_for_each_interrupts_the_rest_with_its_frame():
    exits: list[fx.Exit[Any, Any]] = []

    def item(i: int) -> fx.Effect[None, str]:
        if i == 1:
            return fx.yield_now().and_then(fx.fail("stop"))
        return fx.never.on_exit(lambda ex: fx.sync(lambda: exits.append(ex)))

    fx.run_blocking_exit(fx.for_each([0, 1], item, concurrency=2).with_span("each"))
    assert _interruptor_frame(_interrupt(exits[0])) == "each"
