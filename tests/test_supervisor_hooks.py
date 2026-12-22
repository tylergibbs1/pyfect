"""A supervisor's hooks are user code the runtime calls in the middle of its own
bookkeeping: forking, parking, waking and ending a fiber. One that raises must
leave the fiber and its run as if it had returned: the error goes to
``sys.unraisablehook`` (as Python does for callbacks it cannot raise into), and
the program's outcome is unchanged, with nothing lost and nothing hung.

Effect leaves the runtime in an unspecified state instead (docs/PARITY.md §4).
The racers of a race start with no parent, as in Effect 4.2.1 (also §4).
"""

import sys
from collections.abc import Set as AbstractSet
from typing import Any, cast

import pytest

import pyfect as fx
from pyfect import scope, supervisor, testing
from pyfect.supervisor import CurrentSupervisor

type AnyFiber = fx.Fiber[Any, Any]

HOOKS = ("on_start", "on_end", "on_block", "on_unblock")


class Raising:
    """Raises from one hook; records the others."""

    def __init__(self, hook: str) -> None:
        self.hook = hook
        self.calls: list[str] = []

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self.hook:
            raise RuntimeError(f"{name} failed")

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        self._call("on_start")

    def on_end(self, fiber: AnyFiber, exit: fx.Exit[Any, Any], /) -> None:
        self._call("on_end")

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        self._call("on_block")

    def on_unblock(self, fiber: AnyFiber, /) -> None:
        self._call("on_unblock")


class Counting:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        self.calls.append("on_start")

    def on_end(self, fiber: AnyFiber, exit: fx.Exit[Any, Any], /) -> None:
        self.calls.append("on_end")

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        self.calls.append("on_block")

    def on_unblock(self, fiber: AnyFiber, /) -> None:
        self.calls.append("on_unblock")


@pytest.fixture
def unraisable(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", seen.append)
    return seen


def _handoff(installed: Any) -> fx.Effect[tuple[int, int]]:
    """A child parks on a semaphore (holding nothing), wakes when a permit is
    released, takes it and hands a value through a queue; the parent joins it.
    Every hook runs; afterwards the permit and the item must both be accounted
    for."""

    @fx.gen
    def program():
        sem = yield from fx.Semaphore.make(1)
        queue = yield from fx.Queue[int].bounded(1)
        yield from sem.take(1)
        child = yield from (
            sem.with_permits(queue.offer(7))
            .fork(start_immediately=True)
            .pipe(fx.provide_service(CurrentSupervisor, installed))
        )
        yield from sem.release(1)
        yield from child.join()
        item = yield from queue.take()
        free = yield from sem.available
        return item, free

    return program.timeout("5 seconds").or_die()


@pytest.mark.parametrize("hook", HOOKS)
def test_a_raising_hook_changes_nothing_and_is_reported(hook: str, unraisable: list[Any]):
    raising = Raising(hook)
    assert fx.run_blocking(_handoff(raising)) == (7, 1)
    assert set(raising.calls) == set(HOOKS)
    assert [type(u.exc_value) for u in unraisable] == [RuntimeError] * raising.calls.count(hook)
    assert all(hook in u.err_msg for u in unraisable)


@pytest.mark.parametrize("hook", HOOKS)
def test_a_raising_member_does_not_stop_the_others(hook: str, unraisable: list[Any]):
    raising = Raising(hook)
    counting = Counting()
    assert fx.run_blocking(_handoff(supervisor.combine(raising, counting))) == (7, 1)
    assert counting.calls.count(hook) == raising.calls.count(hook) > 0
    assert len(unraisable) == raising.calls.count(hook)


def test_a_raising_hook_on_a_root_fiber_leaves_it_running(unraisable: list[Any]):
    @fx.gen
    def program():
        root = fx.run_fork(
            fx.succeed(1), context=fx.Context.make(CurrentSupervisor, Raising("on_start"))
        )
        return (yield from root.join())

    assert fx.run_blocking(program) == 1
    assert len(unraisable) == 1


class Starts(Counting):
    def __init__(self) -> None:
        super().__init__()
        self.parents: list[AnyFiber | None] = []

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        self.parents.append(parent)


def test_a_racer_starts_without_a_parent_as_in_effects_race_all():
    starts = Starts()

    @fx.gen
    def program():
        racing = fx.never.race(fx.succeed(1)).pipe(fx.provide_service(CurrentSupervisor, starts))
        return (yield from racing)

    assert fx.run_blocking(program) == 1
    assert starts.parents == [None, None]


class Blocks(Starts):
    """Also what each wait was reported to block on, sets and lists as the list they held."""

    def __init__(self) -> None:
        super().__init__()
        self.blocked_on: list[object] = []

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        many = isinstance(blocked_on, (list, AbstractSet))
        self.blocked_on.append(list(cast("Any", blocked_on)) if many else blocked_on)


def _blocked_on(wait: fx.Effect[Any, Any]) -> fx.Effect[object]:
    """What ``wait``, which does not end by itself, is first reported to block on."""
    blocks = Blocks()

    @fx.gen
    def program():
        fiber = yield from wait.fork(start_immediately=True).pipe(
            fx.provide_service(CurrentSupervisor, blocks)
        )
        yield from fiber.interrupt()
        return blocks.blocked_on[0]

    return program


@testing.effect
def test_a_wait_on_a_primitive_reports_the_primitive():
    queue = yield from fx.Queue[int].bounded(1)
    semaphore = yield from fx.Semaphore.make(0)
    assert (yield from _blocked_on(queue.take())) is queue
    assert (yield from _blocked_on(semaphore.take(1))) is semaphore


@testing.effect
def test_a_concurrent_for_each_reports_the_fibers_it_forked():
    # The last fiber to block is the caller: its children start, and block, first.
    blocks = Blocks()
    each = fx.for_each(range(2), lambda _: fx.never, concurrency="unbounded")
    fiber = yield from each.fork(start_immediately=True).pipe(
        fx.provide_service(CurrentSupervisor, blocks)
    )
    yield from fiber.interrupt()
    children = blocks.blocked_on[2]
    assert isinstance(children, list)
    assert len(cast("list[object]", children)) == 2


@testing.effect
def test_an_interrupted_for_each_reports_the_fibers_still_cleaning_up():
    release = yield from fx.Latch.make()
    blocks = Blocks()

    def child(i: int) -> fx.Effect[None]:
        return fx.never if i == 0 else fx.never.on_interrupt(release.wait())

    each = fx.for_each(range(2), child, concurrency="unbounded")
    fiber = yield from each.fork(start_immediately=True).pipe(
        fx.provide_service(CurrentSupervisor, blocks)
    )
    [_, slow] = cast("list[object]", blocks.blocked_on[2])
    fiber.interrupt_as_unsafe(None)
    assert blocks.blocked_on[3:] == [release, [slow]]
    yield from release.open()
    yield from fiber.await_exit()


@testing.effect
def test_a_fiber_that_waits_for_its_children_to_stop_reports_them():
    release = yield from fx.Latch.make()
    blocks = Blocks()
    parent = yield from (
        release.wait()
        .uninterruptible()
        .fork(start_immediately=True)
        .fork(start_immediately=True)
        .pipe(fx.provide_service(CurrentSupervisor, blocks))
    )
    [child] = parent._children  # pyright: ignore[reportPrivateUsage]
    yield from release.open()
    yield from parent.await_exit()
    assert blocks.blocked_on == [release, [child]]


@testing.effect
def test_a_fork_into_a_closed_scope_reports_the_forker():
    starts = Starts()
    closed = yield from scope.make()
    yield from closed.close(fx.exit.void)
    forker = fx.Fiber.get_current()
    yield from scope.fork_in(fx.never, closed).pipe(fx.provide_service(CurrentSupervisor, starts))
    assert starts.parents == [forker]
