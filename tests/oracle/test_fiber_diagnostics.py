"""Ports of Effect's ``FiberDiagnostics.test.ts``.

Effect's ``Effect.promise(() => new Promise(() => {}))`` (a wait outside the program) is a
``callback`` that is never resumed; ``forkDetach`` is ``fork_daemon``. A turn of Node's
``setImmediate`` is a zero-delay timer of the run's scheduler.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from typing import Any

import pytest

import pyfect as fx
from pyfect import fiber_diagnostics as FD
from pyfect import testing
from pyfect.cause import Die
from pyfect.duration import zero
from pyfect.scheduler import CurrentScheduler
from pyfect.supervisor import Supervisor

type AnyFiber = fx.Fiber[Any, Any]


def _outside_wait() -> fx.Effect[None]:
    """A wait no fiber of the program completes (Effect's never-settling promise)."""
    return fx.callback(lambda _: None)


def _defects(cause: fx.Cause[Any]) -> list[object]:
    return [reason.defect for reason in cause.reasons if isinstance(reason, Die)]


@testing.effect
def test_snapshot_and_stats_report_live_fibers_by_state():
    """snapshot and stats report live fibers by state"""
    diagnostics = FD.make_unsafe()
    deferred: fx.Deferred[None] = fx.Deferred()

    @fx.gen
    def region():
        current = fx.Fiber.get_current()
        assert current is not None
        blocked = yield from deferred.wait().fork(start_immediately=True)
        pending = yield from _outside_wait().fork(start_immediately=True)
        snapshot = yield from FD.snapshot(diagnostics)
        stats = yield from FD.stats(diagnostics)
        return current, blocked, pending, snapshot, stats

    current, blocked, pending, snapshot, stats = yield from region.with_supervisor(diagnostics)
    assert snapshot == [
        FD.Running(current, None),
        FD.Blocked(blocked, current, deferred),
        FD.Pending(pending, current),
    ]
    assert (stats.started, stats.running, stats.blocked, stats.pending) == (3, 1, 1, 1)

    yield from FD.settle(diagnostics)
    after = yield from FD.stats(diagnostics)
    assert (after.started, after.running, after.blocked, after.pending) == (3, 0, 0, 0)
    assert after.changes > stats.changes


@testing.effect
def test_unjoined_defects_reports_unawaited_defects_skips_awaited_ones_and_filters_with_except():
    """unjoinedDefects reports unawaited defects, skips awaited ones, and filters with except"""
    diagnostics = FD.make_unsafe()
    gate: fx.Deferred[None] = fx.Deferred()
    forked: dict[str, AnyFiber] = {}

    @fx.gen
    def region():
        joined = yield from fx.die("joined").fork()
        yield from joined.join().exit()
        forked["lost"] = yield from fx.die("lost").fork_daemon(start_immediately=True)
        abandoned = (
            yield from gate.wait().and_then(fx.die("abandoned")).fork_daemon(start_immediately=True)
        )
        forked["abandoned"] = abandoned
        joiner = yield from abandoned.join().fork(start_immediately=True)
        yield from joiner.interrupt()
        return (yield from fx.die("main"))

    exit = yield from region.with_supervisor(diagnostics).exit()
    assert isinstance(exit, fx.Failure)
    yield from gate.succeed(None)
    yield from FD.settle(diagnostics)
    defects = yield from FD.unjoined_defects(diagnostics)
    assert len(defects) == 3
    assert defects[0].fiber_id == forked["lost"].id
    assert defects[2].fiber_id == forked["abandoned"].id
    assert [_defects(entry.cause) for entry in defects] == [["lost"], ["main"], ["abandoned"]]
    assert (yield from FD.unjoined_defects(diagnostics, except_=exit.cause)) == [
        defects[0],
        defects[2],
    ]


@testing.effect
def test_settle_waits_for_a_fiber_that_is_still_finishing():
    """settle waits for a fiber that is still finishing"""
    diagnostics = FD.make_unsafe()
    scheduler = yield from CurrentScheduler()

    def next_turn(resume: Callable[[fx.Effect[None]], None]) -> None:
        scheduler.call_later(zero, lambda: resume(fx.void))

    fiber = yield from fx.callback(next_turn).fork_daemon().with_supervisor(diagnostics)
    yield from FD.settle(diagnostics)
    assert isinstance(fiber.poll_unsafe(), fx.Success)
    assert (yield from FD.snapshot(diagnostics)) == []


@testing.live
def test_watch_calls_on_stall_once_per_quiet_period_and_again_after_progress():
    """watch calls onStall once per quiet period and again after progress"""
    diagnostics = FD.make_unsafe()
    snapshots: list[Sequence[FD.FiberState]] = []

    @fx.gen
    def program():
        yield from FD.watch(diagnostics, quiet_for="40 millis", on_stall=snapshots.append)
        first = yield from fx.never.fork_daemon().with_supervisor(diagnostics)
        yield from fx.sleep("150 millis")
        assert len(snapshots) == 1
        assert [entry.fiber for entry in snapshots[0]] == [first]
        second = yield from fx.never.fork_daemon().with_supervisor(diagnostics)
        yield from fx.sleep("150 millis")
        assert len(snapshots) == 2
        assert [entry.fiber for entry in snapshots[1]] == [first, second]
        yield from fx.Fiber.interrupt_all([first, second])

    yield from fx.scoped(program)


@testing.live
def test_a_raise_from_on_stall_goes_to_the_unraisable_hook(monkeypatch: pytest.MonkeyPatch):
    """``on_stall`` is a user callback the scheduler's timer calls: its raise reaches
    ``sys.unraisablehook`` and the watch goes on."""
    diagnostics = FD.make_unsafe()
    reported: list[BaseException | None] = []

    def hook(args: sys.UnraisableHookArgs) -> None:
        reported.append(args.exc_value)

    monkeypatch.setattr(sys, "unraisablehook", hook)
    calls: list[int] = []

    def on_stall(states: Sequence[FD.FiberState]) -> None:
        calls.append(len(states))
        raise RuntimeError("on_stall failed")

    @fx.gen
    def program():
        yield from FD.watch(diagnostics, quiet_for="20 millis", on_stall=on_stall)
        first = yield from fx.never.fork_daemon().with_supervisor(diagnostics)
        yield from fx.sleep("100 millis")
        second = yield from fx.never.fork_daemon().with_supervisor(diagnostics)
        yield from fx.sleep("100 millis")
        yield from fx.Fiber.interrupt_all([first, second])

    yield from fx.scoped(program)
    assert calls == [1, 2]
    assert [str(error) for error in reported] == ["on_stall failed"] * 2


def test_a_fiber_diagnostics_is_a_supervisor():
    """``FiberDiagnostics`` is installed like any ``Supervisor``."""
    diagnostics = FD.make_unsafe()
    assert FD.is_fiber_diagnostics(diagnostics)
    assert not FD.is_fiber_diagnostics(object())
    supervisor: Supervisor = diagnostics
    assert supervisor is diagnostics
