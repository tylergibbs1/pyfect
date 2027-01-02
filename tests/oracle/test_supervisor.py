"""Ports of Effect's ``Supervisor.test.ts``.

Each test's docstring is the Effect test title. Effect's ``Supervisor``
reference is ``CurrentSupervisor`` here, and its object literals are classes
with ``on_start`` / ``on_end`` / ``on_block`` / ``on_unblock`` methods.

Adapted, with the reason: "Effect.callback reports its blockedOn option, or undefined without
one" checks that the interrupted wait ran its canceler where Effect checks that its
``AbortSignal`` was aborted; ``fx.callback`` has no signal, its canceler is the cleanup.
"""

from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Any, cast

import pytest

import pyfect as fx
from pyfect import layer, supervisor, testing
from pyfect.context import Context
from pyfect.supervisor import CurrentSupervisor, Supervisor

type AnyFiber = fx.Fiber[Any, Any]


@dataclass
class Event:
    tag: str
    fiber: AnyFiber | None = None
    parent: AnyFiber | None = None
    blocked_on: object | None = None
    # What a collection held when the block was reported.
    members: list[object] | None = None
    label: str | None = None


def _members(blocked_on: object | None) -> list[object] | None:
    if isinstance(blocked_on, (list, AbstractSet)):
        return list(cast("Iterable[object]", blocked_on))
    return None


@dataclass
class Recorder:
    events: list[Event] = field(default_factory=list[Event])

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        self.events.append(Event("start", fiber, parent))

    def on_end(self, fiber: AnyFiber, exit: fx.Exit[Any, Any], /) -> None:
        self.events.append(Event("end", fiber))

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        self.events.append(
            Event("block", fiber, blocked_on=blocked_on, members=_members(blocked_on))
        )

    def on_unblock(self, fiber: AnyFiber, /) -> None:
        self.events.append(Event("unblock", fiber))

    def mark(self, label: str) -> fx.Effect[None]:
        return fx.sync(lambda: self.events.append(Event("mark", label=label)))

    def tags_of(self, fiber: AnyFiber) -> list[str]:
        return [e.tag for e in self.events if e.tag != "mark" and e.fiber is fiber]


@dataclass
class Logging:
    log: list[str]
    name: str

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        self.log.append(f"{self.name} start")

    def on_end(self, fiber: AnyFiber, exit: fx.Exit[Any, Any], /) -> None:
        self.log.append(f"{self.name} end")

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        self.log.append(f"{self.name} block")

    def on_unblock(self, fiber: AnyFiber, /) -> None:
        self.log.append(f"{self.name} unblock")


def _supervised[A, E](eff: fx.Effect[A, E], recorder: Supervisor) -> fx.Effect[A, E]:
    return eff.pipe(fx.provide_service(CurrentSupervisor, recorder))


@fx.fn_untraced
def _block_of(wait: fx.Effect[Any, Any]):
    """Runs ``wait`` in a fiber under a recording supervisor; the block it reported."""
    recorder = Recorder()
    fiber = yield from _supervised(wait.fork(start_immediately=True), recorder)
    block = next((e for e in recorder.events if e.tag == "block" and e.fiber is fiber), None)
    yield from fiber.interrupt()
    assert block is not None, "the fiber did not block"
    return block


# --- events -------------------------------------------------------------------------------


@testing.effect
def test_a_fork_reports_the_forker_as_parent_before_the_forker_continues():
    """a fork reports the forker as parent before the forker continues, and a root fiber has none"""
    recorder = Recorder()
    forker = yield from fx.current_fiber()

    @fx.gen
    def region():
        child = yield from fx.void.fork()
        yield from recorder.mark("forker continues")
        root = fx.run_fork(fx.void, context=Context.make(CurrentSupervisor, recorder))
        return child, root

    child, root = yield from _supervised(region, recorder)
    seen = [e for e in recorder.events if e.tag in ("start", "mark")]
    assert seen == [
        Event("start", child, forker),
        Event("mark", label="forker continues"),
        Event("start", root, None),
    ]


@testing.effect
def test_a_wait_that_completes_at_once_or_a_yield_does_not_block():
    """a wait that completes at once, or a yield, does not block"""
    recorder = Recorder()
    at_once: fx.Effect[None] = fx.callback(lambda resume: resume(fx.void))
    child = yield from _supervised(at_once.and_then(fx.yield_now()).fork(), recorder)
    yield from child.join()
    assert recorder.tags_of(child) == ["start", "end"]


@testing.effect
def test_a_blocked_fiber_unblocks_when_its_wait_completes_or_it_is_interrupted():
    """a blocked fiber unblocks when its wait completes or it is interrupted"""
    recorder = Recorder()
    deferred = fx.Deferred[int]()
    # A wait with a cleanup effect, which runs when it is interrupted.
    with_cleanup: fx.Effect[None] = fx.callback(lambda _resume: fx.void)
    completed, interrupted, cleaned_up = yield from _supervised(
        fx.all(
            [
                deferred.wait().fork(start_immediately=True),
                fx.never.fork(start_immediately=True),
                with_cleanup.fork(start_immediately=True),
            ]
        ),
        recorder,
    )
    assert recorder.tags_of(completed) == ["start", "block"]
    yield from deferred.succeed(1)
    yield from completed.join()
    yield from interrupted.interrupt()
    yield from cleaned_up.interrupt()
    for fiber in (completed, interrupted, cleaned_up):
        assert recorder.tags_of(fiber) == ["start", "block", "unblock", "end"]


@testing.effect
def test_a_fiber_keeps_its_first_supervisor_when_its_context_changes():
    """a fiber keeps its first Supervisor when its context changes, and its forks take the new one"""  # noqa: E501
    first = Recorder()
    second = Recorder()
    inner_fork = _supervised(fx.void.fork(), second)
    outer = yield from _supervised(inner_fork.fork(), first)
    inner = yield from outer.join()
    yield from inner.await_exit()
    assert first.tags_of(outer) == ["start", "end"]
    assert second.tags_of(outer) == []
    assert second.tags_of(inner) == ["start", "end"]
    assert first.tags_of(inner) == []


# --- blocked on ---------------------------------------------------------------------------


@testing.effect
def test_a_deferred_wait_reports_the_deferred():
    """a Deferred wait reports the Deferred"""
    deferred = fx.Deferred[None]()
    block = yield from _block_of(deferred.wait())
    assert block.blocked_on is deferred


@testing.effect
def test_a_race_reports_the_set_of_fibers_it_forked():
    """a race reports the Set of fibers it forked"""
    block = yield from _block_of(fx.never.race(fx.never))
    assert isinstance(block.blocked_on, AbstractSet)
    assert block.members is not None
    assert len(block.members) == 2
    assert all(isinstance(member, fx.Fiber) for member in block.members)


@pytest.mark.parametrize("wait", [fx.Fiber.await_all, fx.Fiber.join_all, fx.Fiber.interrupt_all])
@testing.effect
def test_a_wait_for_several_fibers_reports_a_list_of_them(
    wait: Callable[[Iterable[AnyFiber]], fx.Effect[object]],
):
    """(pyfect) awaitAll, joinAll and interruptAll report an array of the fibers"""
    gate = fx.Deferred[None]()
    first = yield from gate.wait().uninterruptible().fork_daemon()
    second = yield from gate.wait().uninterruptible().fork_daemon()
    recorder = Recorder()
    waiting = yield from _supervised(wait(iter([first, second])).fork_daemon(), recorder)
    while "block" not in recorder.tags_of(waiting):
        yield from fx.yield_now()
    [block] = [e for e in recorder.events if e.tag == "block" and e.fiber is waiting]
    assert isinstance(block.blocked_on, list)
    assert block.members == [first, second]
    yield from gate.succeed(None)
    yield from waiting.await_exit()


@testing.effect
def test_a_transaction_that_retries_reports_the_tx_refs_it_read():
    """a transaction that retries reports the TxRefs it read"""
    first = yield from fx.TxRef.make(0)
    second = yield from fx.TxRef.make(0)

    @fx.gen
    def body():
        yield from first.get()
        yield from second.get()
        return (yield from fx.tx_retry)

    block = yield from _block_of(fx.tx(body))
    assert isinstance(block.blocked_on, list)
    assert block.members == [first, second]


@testing.effect
def test_effect_callback_reports_its_blocked_on_option_or_undefined_without_one():
    """Effect.callback reports its blockedOn option, or undefined without one"""
    blocked_on = object()
    cancelled: list[bool] = []
    with_option: fx.Effect[None] = fx.callback(
        lambda _resume: fx.sync(lambda: cancelled.append(True)), blocked_on=blocked_on
    )
    assert (yield from _block_of(with_option)).blocked_on is blocked_on
    assert cancelled == [True]
    without: fx.Effect[None] = fx.callback(lambda _resume: None)
    assert (yield from _block_of(without)).blocked_on is None


# --- installation and composition ---------------------------------------------------------


@testing.effect
def test_combine_calls_each_supervisor_once_outer_first_even_when_the_combinations_overlap():
    """combine calls each Supervisor once, outer first, even when the combinations overlap"""
    log: list[str] = []
    a = Logging(log, "a")
    b = Logging(log, "b")
    c = Logging(log, "c")
    ab = supervisor.combine(a, b)
    fiber = yield from fx.current_fiber()

    def starts(s: Supervisor) -> list[str]:
        log.clear()
        s.on_start(fiber, None)
        return [*log]

    assert starts(supervisor.combine(ab, supervisor.combine(b, c))) == [
        "a start",
        "b start",
        "c start",
    ]
    assert starts(supervisor.combine(a, ab)) == ["a start", "b start"]


@testing.effect
def test_supervisor_layer_adds_to_the_supervisor_in_place_unless_it_is_already_there():
    """Supervisor.layer adds to the Supervisor in place, unless it is already there"""
    log: list[str] = []
    a = Logging(log, "a")
    yield from (
        fx.void.fork()
        .and_then(fx.yield_now())
        .pipe(layer.provide(supervisor.layer(a)))
        .pipe(layer.provide(supervisor.layer(Logging(log, "b"))))
        .pipe(fx.provide_service(CurrentSupervisor, a))
    )
    assert log == ["a start", "b start", "a end", "b end"]


@testing.effect
def test_effect_with_supervisor_observes_its_own_child_fiber_and_what_it_forks():
    """Effect.withSupervisor observes its own child fiber and what it forks, and returns the result"""  # noqa: E501
    recorder = Recorder()
    caller = yield from fx.current_fiber()

    @fx.gen
    def region():
        forked = yield from fx.void.fork()
        return (yield from fx.current_fiber()), forked, "result"

    region_fiber, forked, result = yield from region.with_supervisor(recorder)
    assert result == "result"
    assert region_fiber is not caller
    starts = [(e.fiber, e.parent) for e in recorder.events if e.tag == "start"]
    assert starts == [(region_fiber, caller), (forked, region_fiber)]
