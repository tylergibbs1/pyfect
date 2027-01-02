"""The fibers an OTLP exporter sends its batches on."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from pyfect._core import _WithFiber
from pyfect._fiber import Fiber, current_run_scheduler
from pyfect._fiber_collections import CapturedRuntime
from pyfect._root import new_root, run_has_ended, start_root
from pyfect.cause import Cause
from pyfect.clock import ClockService, now_millis_unsafe
from pyfect.effect import Effect, succeed, suspend, sync
from pyfect.logger import log_warning
from pyfect.observability._otlp_batches import Batches, ExportTimer
from pyfect.scheduler import Scheduler

_COOLDOWN_MILLIS: Final = 60_000


@dataclass(slots=True, eq=False)
class _Pause:
    """One pause after a failed export. ``over`` only ever becomes true, so ending
    a pause cannot end a newer one, nor can the clock going back restart it."""

    until: Final[int]
    over: bool = False


class _Cooldown:
    """The 60 seconds without exports after one that failed."""

    __slots__ = ("_clock", "_pause")

    def __init__(self, clock: ClockService) -> None:
        self._clock = clock
        self._pause: _Pause | None = None

    def is_on(self) -> bool:
        current = self._pause
        if current is None or current.over:
            return False
        if now_millis_unsafe(self._clock) < current.until:
            return True
        current.over = True
        return False

    def start(self) -> bool:
        """Start one unless one is on; whether it did."""
        if self.is_on():
            return False
        self._pause = _Pause(now_millis_unsafe(self._clock) + _COOLDOWN_MILLIS)
        return True


class Workers:
    """Sends ``batches`` with ``send``, each worker one batch after another.

    The workers a push or the interval starts are fibers of the run that made the
    exporter (``runtime``). Those of a flush are fibers of its own run: the
    exporter's may have ended, or be blocked by the flush."""

    __slots__ = ("_batches", "_cooldown", "_label", "_runtime", "_send", "_timer", "_worker")

    def __init__(
        self,
        batches: Batches,
        timer: ExportTimer,
        send: Callable[[list[Any]], Effect[None, Any]],
        *,
        label: str,
        runtime: CapturedRuntime,
        clock: ClockService,
    ) -> None:
        self._batches = batches
        self._timer = timer
        self._send = send
        self._label = label
        self._runtime = runtime
        self._cooldown = _Cooldown(clock)
        self._worker: Effect[None] = _WithFiber(self._work)

    def is_stopped(self) -> bool:
        return self._batches.closed or self._cooldown.is_on()

    def _export(self, items: list[Any]) -> Effect[None]:
        return (
            suspend(lambda: self._send(items))
            .catch_cause(self._disable)
            .annotate_logs({"package": "pyfect", "module": self._label})
        )

    def _disable(self, cause: Cause[object]) -> Effect[None]:
        started = self._cooldown.start()
        self._batches.discard()
        if not started:
            return succeed(None)
        return log_warning("Disabling exporter for 60 seconds", cause)

    def _work(self, fiber: Fiber[Any, Any]) -> Effect[None]:
        """Send batches while there are any. The fiber is uninterruptible but for the
        export, so every batch it claims settles."""
        items = None if self.is_stopped() else self._batches.claim(fiber)
        if items is None:
            return succeed(None)
        # ``exit``: a logger that raises ends the export, not the worker.
        sent = self._export(items).interruptible().exit()
        return sent.flat_map(lambda _: self._settle(fiber))

    def _settle(self, fiber: Fiber[Any, Any]) -> Effect[None]:
        self._batches.settle(fiber)
        self._timer.disarm_if_idle()
        self._batches.wake()
        return self._worker

    def _start(self, run: Scheduler) -> None:
        """Start the exports there is room for on ``run``, which is running here. A
        worker has claimed its batch once it has started, unless it runs later (too many
        runs are nested): it then goes on with the other batches itself."""
        while not self.is_stopped() and self._batches.can_start():
            fiber = new_root(run, self._runtime.context, uninterruptible=True)
            start_root(fiber, self._worker)
            if fiber not in self._batches.in_flight:
                return

    def start_full_batches(self) -> None:
        run = self._runtime.run_scheduler
        if current_run_scheduler() is run:
            self._start(run)
        elif not run_has_ended(run):
            start = sync(lambda: self._start(run))
            self._runtime.fork(start, uninterruptible=True, scheduler=None)

    def drain(self, fiber: Fiber[Any, Any]) -> Effect[None]:
        """Send everything accepted so far, or a fresh snapshot, and wait for it and for
        every export in flight. Interrupting it only ends the wait."""
        batches = self._batches
        batches.forget_lost()
        if self.is_stopped():
            return batches.wait(batches.started)
        target = batches.request()
        self._start(fiber._run_scheduler)
        return batches.wait(target)

    def close(self) -> None:
        """Stop for good. It does not wait for the exports it interrupts, which an
        uninterruptible client could hold up for ever."""
        exporting = self._batches.close()
        self._batches.wake()
        for fiber in exporting:
            fiber.interrupt_as_unsafe(None)
