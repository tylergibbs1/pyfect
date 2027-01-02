"""What an OTLP exporter has to send: its queue, how far its exports have got,
and the interval that sends what does not fill a batch."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import sys
import threading
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, Never

from pyfect._fiber import Fiber
from pyfect._root import run_has_ended
from pyfect._waiters import WaitList
from pyfect.clock import sleep
from pyfect.duration import Duration
from pyfect.effect import Effect, gen
from pyfect.latch import Latch

type Pushed = Literal["queued", "full batch", "dropped"]


class Batches:
    """What an exporter has to send and how far it has got, for any thread.

    Progress counts items, or snapshots when each batch is one (``snapshots``).
    ``requested`` is how far callers asked to drain and ``started`` how far the
    batches claimed so far reach. ``in_flight`` has the fiber of each export with
    the offset its batch starts at, the earliest first. So everything before the
    first of them is ``settled``, in whatever order the exports end.

    Nothing is called while the lock is held, and no item freed. The garbage
    collector can still run a destructor there, which may push: the lock lets
    it, and ``_changing`` keeps that push from starting an export."""

    __slots__ = (
        "_batch_size",
        "_changing",
        "_concurrency",
        "_lock",
        "_queue",
        "_queue_size",
        "_requested",
        "_settled",
        "_snapshots",
        "_waiters",
        "_waiting",
        "closed",
        "in_flight",
        "started",
    )

    def __init__(
        self, *, batch_size: int, queue_size: int, concurrency: int, snapshots: bool
    ) -> None:
        self._batch_size = batch_size
        self._queue_size = queue_size
        self._concurrency = concurrency
        self._snapshots = snapshots
        self._lock = threading.RLock()
        self._changing = False
        self._queue: deque[Any] = deque()
        self._requested = 0
        self._settled = 0
        self._waiting = threading.Lock()
        self._waiters = WaitList(self._waiting)
        self.closed = False
        self.in_flight: dict[Fiber[Any, Any], int] = {}
        self.started = 0

    @contextmanager
    def _change(self) -> Generator[None]:
        with self._lock:
            self._changing = True
            try:
                yield
                first = next(iter(self.in_flight.values()), self.started)
                self._settled = sys.maxsize if self.closed else first
            finally:
                self._changing = False

    def push(self, item: Any) -> Pushed:
        with self._lock:
            if len(self._queue) >= self._queue_size:
                return "dropped"
            self._queue.append(item)
            full = len(self._queue) >= self._batch_size and not self._changing
        return "full batch" if full else "queued"

    def is_empty(self) -> bool:
        return not self._queue

    def can_start(self) -> bool:
        """Whether there is a batch to send, and room for its export."""
        wanted = self._requested > self.started or len(self._queue) >= self._batch_size
        return wanted and len(self.in_flight) < self._concurrency and not self.closed

    def claim(self, fiber: Fiber[Any, Any]) -> list[Any] | None:
        """The next batch, for ``fiber`` to send."""
        with self._change():
            if not self.can_start():
                return None
            size = min(len(self._queue), self._batch_size)
            self.in_flight[fiber] = self.started
            self.started += 1 if self._snapshots else size
            return [self._queue.popleft() for _ in range(size)]

    def request(self) -> int:
        """Ask for all that is queued now, or a fresh snapshot: the offset it ends at."""
        with self._change():
            target = self.started + (1 if self._snapshots else len(self._queue))
            self._requested = max(self._requested, target)
            return target

    def settle(self, fiber: Fiber[Any, Any]) -> None:
        """The export of ``fiber`` is over."""
        with self._change():
            del self.in_flight[fiber]

    def forget_lost(self) -> None:
        """Count the exports whose run has ended as over: nothing will settle them."""
        with self._change():
            for fiber in list(self.in_flight):
                if run_has_ended(fiber._run_scheduler):
                    del self.in_flight[fiber]

    def discard(self) -> None:
        """Drop the queue. What was requested of it counts as started, so that its
        waiters wait only for the exports in flight."""
        with self._change():
            dropped, self._queue = self._queue, deque()
            self._requested = self.started = max(self._requested, self.started)
        dropped.clear()

    def close(self) -> list[Fiber[Any, Any]]:
        """Start nothing more and let every waiter go; the fibers still exporting."""
        self.closed = True
        self.discard()
        self.forget_lost()
        return list(self.in_flight)

    def wake(self) -> None:
        """Resume the waiters whose batches have settled."""
        with self._waiting:
            self._waiters.notify_ready()

    def wait(self, target: int) -> Effect[None]:
        """Wait until every batch before ``target`` has settled."""
        return self._waiters.wait(lambda: self._settled >= target, self)


@dataclass(frozen=True, slots=True)
class ExportTimer:
    """The export interval: ``armed`` is open while there is something to
    export. A push from any thread queues its item before opening it, and a
    disarm checks the queue again after closing it, so no push is stranded.
    ``wake`` cuts a sleep short once an export disarmed it."""

    batches: Batches
    armed: Latch
    keep_armed: bool
    wake: Latch = field(default_factory=Latch)

    def disarm_if_idle(self) -> None:
        batches = self.batches
        if self.keep_armed or batches.in_flight or not batches.is_empty():
            return
        if not self.armed.close_unsafe():
            return
        if batches.is_empty():
            self.wake.open_unsafe()
        else:
            self.armed.open_unsafe()


def flush_every(interval: Duration, timer: ExportTimer, flush: Effect[None]) -> Effect[Never]:
    """Flush once ``interval`` has passed since ``timer`` was armed, over and over."""

    @gen
    def run():
        while True:
            timer.wake.close_unsafe()
            yield from timer.armed.wait()
            expired = yield from sleep(interval).as_(True).race(timer.wake.wait().as_(False))
            if expired:
                yield from flush
                timer.disarm_if_idle()

    return run
