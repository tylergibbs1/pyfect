"""Which fibers a part of a program started and what each one is doing (Effect's
``FiberDiagnostics``): a ``Supervisor`` that keeps the live fibers it sees, in start order,
and the defects of fibers that ended without anyone waiting for them.

Install one with ``eff.with_supervisor(diagnostics)`` (or ``supervisor.layer``) and read it
with ``snapshot`` and ``stats``. ``settle`` waits until the fibers stop changing and all wait
on something the program itself must complete; ``unjoined_defects`` lists the defects no
fiber saw; ``watch`` calls back when the fibers stop changing for a while (a hang)::

    diagnostics = fiber_diagnostics.make_unsafe()
    yield from main.with_supervisor(diagnostics)
    yield from fiber_diagnostics.settle(diagnostics)
    assert (yield from fiber_diagnostics.unjoined_defects(diagnostics)) == []
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Literal, final

from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect.cause import Cause, Die
from pyfect.duration import Input as DurationInput
from pyfect.duration import from_input_unsafe, millis, zero
from pyfect.effect import callback, gen, succeed, sync
from pyfect.exit import Exit, Failure
from pyfect.scheduler import Cancel, CurrentScheduler, Scheduler
from pyfect.scope import Scope, acquire_release

type AnyFiber = Fiber[Any, Any]


@dataclass(frozen=True, slots=True)
class Running:
    """A live fiber that is running or ready to run."""

    fiber: AnyFiber
    parent: AnyFiber | None


@dataclass(frozen=True, slots=True)
class Blocked:
    """A live fiber waiting on ``blocked_on``, something the program itself completes (see
    ``pyfect.supervisor`` for what each wait reports)."""

    fiber: AnyFiber
    parent: AnyFiber | None
    blocked_on: object


@dataclass(frozen=True, slots=True)
class Pending:
    """A live fiber waiting on something outside the program (I/O, a timer, a thread)."""

    fiber: AnyFiber
    parent: AnyFiber | None


type FiberState = Running | Blocked | Pending
"""A live fiber and what it is doing. ``parent`` is the fiber that forked it, if this
``FiberDiagnostics`` saw that one too."""


@dataclass(frozen=True, slots=True)
class Stats:
    """``started``: the fibers seen to start; ``changes``: how many times any of them
    started, ended, blocked or unblocked; then the live ones by state."""

    started: int
    changes: int
    running: int
    blocked: int
    pending: int


@dataclass(frozen=True, slots=True)
class UnjoinedDefect:
    """A fiber that died with ``cause`` while no fiber was waiting for it."""

    fiber_id: int
    cause: Cause[Any]


type _Tag = Literal["Running", "Blocked", "Pending"]

_MAX_DEFECTS = 100


class _Record:
    __slots__ = ("blocked_on", "parent", "tag")

    def __init__(self, parent: AnyFiber | None) -> None:
        self.parent = parent
        self.tag: _Tag = "Running"
        self.blocked_on: object | None = None

    def state(self, fiber: AnyFiber) -> FiberState:
        match self.tag:
            case "Running":
                return Running(fiber, self.parent)
            case "Pending":
                return Pending(fiber, self.parent)
            case "Blocked":
                return Blocked(fiber, self.parent, self.blocked_on)


def _awaits(blocked_on: object | None, fiber: AnyFiber) -> bool:
    if blocked_on is fiber:
        return True
    if isinstance(blocked_on, (AbstractSet, list)):
        return any(member is fiber for member in blocked_on)  # pyright: ignore[reportUnknownVariableType]
    return False


@final
class FiberDiagnostics:
    """A ``Supervisor`` that records the fibers it sees; read it with this module's
    functions. Its hooks run on the threads running the fibers, under a lock of its own."""

    __slots__ = ("_changes", "_defects", "_live", "_lock", "_started")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: dict[AnyFiber, _Record] = {}
        """The live fibers in start order."""
        self._defects: list[UnjoinedDefect] = []
        self._started = 0
        self._changes = 0

    def __repr__(self) -> str:
        return f"FiberDiagnostics({stats_unsafe(self)})"

    # --- Supervisor ---------------------------------------------------------------

    def on_start(self, fiber: AnyFiber, parent: AnyFiber | None, /) -> None:
        with self._lock:
            # A parent this saw is still live when it forks.
            seen = parent is not None and parent in self._live
            self._live[fiber] = _Record(parent if seen else None)
            self._started += 1
            self._changes += 1

    def on_end(self, fiber: AnyFiber, exit: Exit[Any, Any], /) -> None:
        with self._lock:
            if self._live.pop(fiber, None) is None:
                return
            self._changes += 1
            if not isinstance(exit, Failure) or not exit.cause.has_dies:
                return
            if any(_awaits(record.blocked_on, fiber) for record in self._live.values()):
                return
            if len(self._defects) == _MAX_DEFECTS:
                del self._defects[0]
            self._defects.append(UnjoinedDefect(fiber.id, exit.cause))

    def on_block(self, fiber: AnyFiber, blocked_on: object | None, /) -> None:
        with self._lock:
            record = self._live.get(fiber)
            if record is None:
                return
            record.tag = "Pending" if blocked_on is None else "Blocked"
            record.blocked_on = blocked_on
            self._changes += 1

    def on_unblock(self, fiber: AnyFiber, /) -> None:
        with self._lock:
            record = self._live.get(fiber)
            if record is None or record.tag == "Running":
                return
            record.tag = "Running"
            record.blocked_on = None
            self._changes += 1

    # --- reads, under the lock -----------------------------------------------------

    def _snapshot(self) -> list[FiberState]:
        with self._lock:
            return [record.state(fiber) for fiber, record in self._live.items()]

    def _stats(self) -> Stats:
        with self._lock:
            tags = [record.tag for record in self._live.values()]
            return Stats(
                started=self._started,
                changes=self._changes,
                running=tags.count("Running"),
                blocked=tags.count("Blocked"),
                pending=tags.count("Pending"),
            )

    def _defects_copy(self) -> list[UnjoinedDefect]:
        with self._lock:
            return list(self._defects)

    def _progress(self) -> tuple[int, int, bool]:
        """The change count, the live count, and whether every live fiber is blocked."""
        with self._lock:
            records = self._live.values()
            return (
                self._changes,
                len(self._live),
                all(record.tag == "Blocked" for record in records),
            )


def is_fiber_diagnostics(value: object) -> bool:
    return isinstance(value, FiberDiagnostics)


def make_unsafe() -> FiberDiagnostics:
    """A new ``FiberDiagnostics`` that has seen nothing."""
    return FiberDiagnostics()


def make() -> Effect[FiberDiagnostics]:
    return sync(FiberDiagnostics)


def snapshot_unsafe(self: FiberDiagnostics) -> list[FiberState]:
    """The live fibers in start order, each with what it is doing."""
    return self._snapshot()  # pyright: ignore[reportPrivateUsage]


def snapshot(self: FiberDiagnostics) -> Effect[list[FiberState]]:
    return sync(lambda: snapshot_unsafe(self))


def stats_unsafe(self: FiberDiagnostics) -> Stats:
    return self._stats()  # pyright: ignore[reportPrivateUsage]


def stats(self: FiberDiagnostics) -> Effect[Stats]:
    return sync(lambda: stats_unsafe(self))


def unjoined_defects_unsafe(
    self: FiberDiagnostics, *, except_: Cause[Any] | None = None
) -> list[UnjoinedDefect]:
    """The defects of fibers that died while no fiber waited for them, oldest first (the
    last 100). With ``except_``, only those with a defect ``except_`` does not hold, such as
    the main fiber's own cause that reported them already."""
    defects = self._defects_copy()  # pyright: ignore[reportPrivateUsage]
    if except_ is None:
        return defects
    held = [reason.defect for reason in except_.reasons if isinstance(reason, Die)]
    return [
        entry
        for entry in defects
        if any(
            isinstance(reason, Die) and not any(reason.defect is d for d in held)
            for reason in entry.cause.reasons
        )
    ]


def unjoined_defects(
    self: FiberDiagnostics, *, except_: Cause[Any] | None = None
) -> Effect[list[UnjoinedDefect]]:
    return sync(lambda: unjoined_defects_unsafe(self, except_=except_))


_SETTLE_TURNS = 10


def _next_turn(scheduler: Scheduler) -> Effect[None]:
    """Resume once the scheduler has run what is queued now (Effect's ``setImmediate``)."""

    def register(resume: Callable[[Effect[None]], None]) -> Effect[None]:
        cancel = scheduler.call_later(zero, lambda: resume(succeed(None)))
        return sync(cancel)

    return callback(register)


def settle(self: FiberDiagnostics) -> Effect[None]:
    """Wait, a turn of the scheduler at a time and at most 10 turns, until the fibers stop
    changing and every live one is blocked on the program (or none is left)."""

    def body():
        scheduler = yield from CurrentScheduler()
        for _ in range(_SETTLE_TURNS):
            changes, live, _ = self._progress()  # pyright: ignore[reportPrivateUsage]
            if live == 0:
                return
            yield from _next_turn(scheduler)
            after, _, all_blocked = self._progress()  # pyright: ignore[reportPrivateUsage]
            if after == changes and all_blocked:
                return

    return gen(body)


@final
class _Watch:
    """``watch``'s timer: a scheduler timer outside every fiber, so it neither shows in the
    diagnostics nor counts as a change."""

    __slots__ = (
        "_cancel",
        "_every",
        "_lock",
        "_on_stall",
        "_quiet_for",
        "_scheduler",
        "_seen",
        "_self",
        "_since",
        "_stalled",
        "_stopped",
    )

    def __init__(
        self,
        diagnostics: FiberDiagnostics,
        scheduler: Scheduler,
        quiet_for: float,
        on_stall: Callable[[Sequence[FiberState]], None],
    ) -> None:
        self._self = diagnostics
        self._scheduler = scheduler
        self._quiet_for = quiet_for
        self._on_stall = on_stall
        self._every = millis(max(10.0, min(1000.0, quiet_for * 1000 / 4)))
        self._lock = threading.Lock()
        self._seen = diagnostics._progress()[0]  # pyright: ignore[reportPrivateUsage]
        self._since = time.monotonic()
        self._stalled = False
        self._stopped = False
        self._cancel: Cancel = self._schedule()

    def _schedule(self) -> Cancel:
        return self._scheduler.call_later(self._every, self._tick, daemon=True)

    def _tick(self) -> None:
        changes, live, _ = self._self._progress()  # pyright: ignore[reportPrivateUsage]
        now = time.monotonic()
        stall = False
        with self._lock:
            if self._stopped:
                return
            if changes != self._seen:
                self._seen, self._since, self._stalled = changes, now, False
            elif not self._stalled and live > 0 and now - self._since >= self._quiet_for:
                self._stalled = stall = True
            self._cancel = self._schedule()
        if stall:
            self._call(snapshot_unsafe(self._self))

    def _call(self, states: Sequence[FiberState]) -> None:
        # A raise from the user's callback must not reach the scheduler running the timer.
        try:
            self._on_stall(states)
        except Exception as exc:
            sys.unraisablehook(_StallError(exc, self._on_stall))

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            cancel = self._cancel
        cancel()


@final
class _StallError:
    """What ``sys.unraisablehook`` reads for a raise from ``on_stall``."""

    __slots__ = ("err_msg", "exc_traceback", "exc_type", "exc_value", "object")

    def __init__(self, exc: Exception, on_stall: object) -> None:
        self.exc_type: type[BaseException] = type(exc)
        self.exc_value: BaseException | None = exc
        self.exc_traceback = exc.__traceback__
        self.err_msg: str | None = "Exception ignored in FiberDiagnostics.watch on_stall"
        self.object: object = on_stall


def watch(
    self: FiberDiagnostics,
    *,
    quiet_for: DurationInput,
    on_stall: Callable[[Sequence[FiberState]], None],
) -> Effect[None, Any, Scope]:
    """Until the scope closes, call ``on_stall`` with a snapshot once the live fibers have
    not changed for ``quiet_for`` (real time), and again only after they change. It is
    checked every quarter of ``quiet_for`` (from 10 ms to a second), on a timer of the
    current scheduler; a raise from ``on_stall`` goes to ``sys.unraisablehook``."""
    quiet = from_input_unsafe(quiet_for).to_seconds()

    def body():
        scheduler = yield from CurrentScheduler()
        yield from acquire_release(
            sync(lambda: _Watch(self, scheduler, quiet, on_stall)),
            lambda watcher, _: sync(watcher.stop),
        )

    return gen(body)


__all__ = [
    "Blocked",
    "FiberDiagnostics",
    "FiberState",
    "Pending",
    "Running",
    "Stats",
    "UnjoinedDefect",
    "is_fiber_diagnostics",
    "make",
    "make_unsafe",
    "settle",
    "snapshot",
    "snapshot_unsafe",
    "stats",
    "stats_unsafe",
    "unjoined_defects",
    "unjoined_defects_unsafe",
    "watch",
]
