"""``Semaphore``: limit how many fibers do something at once."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Never, Unpack

from pyfect._core import (
    WOKEN,
    Effect,
    Restore,
    _Callback,
    _FromExit,
    _Succeed,
    _Suspend,
    _Sync,
    _WithFiber,
    run_known,
    uninterruptible_mask,
)
from pyfect._effect_args import require_effect
from pyfect._effect_base import Frame, Step
from pyfect._fiber import current_fiber
from pyfect._primitives import _OnExit
from pyfect._waiters import of_this_run, wake_soon
from pyfect.exit import Exit, Failure, Success
from pyfect.option import Option, Some
from pyfect.scope import CloseableScope, Scope

if TYPE_CHECKING:
    from pyfect._fiber import Fiber
    from pyfect.tracer._model import SpanOptions

_VOID: Effect[None] = _Succeed(None)
_ACQUIRED: Exit[None, Never] = Success(None)


class _Waiter:
    """A queued request for ``n`` permits. It keeps its place until it takes
    them or leaves; a wake only resumes it to check again (Effect 4.1.2)."""

    __slots__ = ("fiber", "n", "resume")

    def __init__(self, n: int) -> None:
        self.n = n
        self.resume: Callable[[Effect[None]], None] | None = None
        # The parked fiber, once ``resume`` is set.
        self.fiber: Fiber[Any, Any] | None = None


class _Turn(Frame):
    """Keep a queued request on the stack until its claim step. That step
    takes the permits if the request is first among those that fit, or parks
    again. An interruption removes the request. For a traced wait, end the
    span in the same step that claims the permits or removes the request."""

    __slots__ = ("end_span", "loop", "semaphore", "then", "waiter")

    def __init__(
        self,
        semaphore: Semaphore,
        waiter: _Waiter,
        restore: Restore,
        then: Callable[[Fiber[Any, Any]], Effect[Any, Any, Any]],
        end_span: Callable[[Exit[Any, Any]], None] | None,
    ) -> None:
        self.semaphore = semaphore
        self.waiter = waiter
        # Effect's flatMap(wait, () => claim) puts the wait under restore,
        # then runs the claim in its own step with this cleanup frame still on
        # the stack. A wake that loses its turn repeats the same wait.
        wait = restore(_Callback(semaphore._park(waiter), semaphore))
        self.loop = wait.and_then(_VOID)
        self.then = then
        self.end_span = end_span

    def _on_success(self, value: Any, fiber: Fiber[Any, Any]) -> Step:
        semaphore = self.semaphore
        with semaphore._lock:
            if semaphore._first_available() is not self.waiter:
                fiber._push(self)
                return self.loop
            semaphore._taken += self.waiter.n
            woken = semaphore._leave(self.waiter)
        _resume_all(woken)
        # As Effect: claim, guard the permits (``then``), then end the span,
        # in one step, so no yield lengthens the span.
        acquired = self.then(fiber)
        if self.end_span is not None:
            self.end_span(_ACQUIRED)
        return run_known(acquired)

    def _on_failure(self, cause: Any, fiber: Fiber[Any, Any]) -> Step:
        semaphore = self.semaphore
        with semaphore._lock:
            woken = semaphore._leave(self.waiter)
        _resume_all(woken)
        if self.end_span is not None:
            self.end_span(Failure(cause))
        return super()._on_failure(cause, fiber)


class _Take(Effect[Any, Any, Any]):
    """Take ``n`` permits and continue with ``then(fiber)`` in the same step, or
    queue a request, install its ``_Turn`` and park, also in one step, so no
    interrupt can leave a request queued with nobody waiting on it.
    ``restore`` makes only the park interruptible. With ``trace``, a queued
    request makes a span of that name and options, ended when the wait
    ends."""

    __slots__ = ("n", "restore", "semaphore", "then", "trace")

    def __init__(
        self,
        semaphore: Semaphore,
        n: int,
        restore: Restore,
        then: Callable[[Fiber[Any, Any]], Effect[Any, Any, Any]],
        trace: tuple[str, SpanOptions] | None = None,
    ) -> None:
        self.semaphore = semaphore
        self.n = n
        self.restore = restore
        self.then = then
        self.trace = trace

    def _step(self, fiber: Fiber[Any, Any]) -> Step:
        semaphore = self.semaphore
        n = self.n
        with semaphore._lock:
            if semaphore._free >= n and semaphore._first_available() is None:
                semaphore._taken += n
                waiter = None
            else:
                waiter = semaphore._queue(n)
        if waiter is None:
            return run_known(self.then(fiber))
        turn = _Turn(semaphore, waiter, self.restore, self.then, None)
        fiber._push(turn)
        if self.trace is not None:
            # With the turn on the stack: a tracer that raises takes the request out.
            turn.end_span = _wait_span(fiber, *self.trace)
        return turn.loop


def _wait_span(
    fiber: Fiber[Any, Any], name: str, options: SpanOptions
) -> Callable[[Exit[Any, Any]], None]:
    """A span of the fiber's, started now; what ends it."""
    from pyfect.clock import Clock
    from pyfect.tracer._refs import TracerTimingEnabled
    from pyfect.tracer._spans import _SpanEnder, make_span_unsafe

    span = make_span_unsafe(fiber, name, options)
    return _SpanEnder(span, fiber.get_ref(Clock), fiber.get_ref(TracerTimingEnabled))


def _as_is[A, E, R](effect: Effect[A, E, R]) -> Effect[A, E, R]:
    return effect


_ABSENT = object()


class Semaphore:
    """Permits shared by fibers. Requests queue in arrival order: a request
    takes permits at once only when they are free and no queued request
    fits in them, so a holder that releases and takes again goes behind
    those already waiting. A queued request larger than the free permits
    keeps its place but is overtaken by smaller ones behind it. A release
    resumes, in one scheduled task, the queued requests its free permits
    cover; each then checks again."""

    __slots__ = ("_lock", "_permits", "_smallest_request", "_taken", "_waiters")

    def __init__(self, permits: int) -> None:
        self._permits = permits
        self._taken = 0
        # Runs on other threads share a semaphore: its counts and queue change
        # holding this; nobody is resumed while it is held.
        self._lock = threading.Lock()
        # A dict as an insertion-ordered set: a request leaves from anywhere.
        self._waiters: dict[_Waiter, None] = {}
        # A lower bound on the permits of queued requests, so a scan stops
        # once no request can fit (Effect's ``waiterPermitsLowerBound``).
        # Leaving keeps it until the queue empties: only a longer scan.
        self._smallest_request: float = math.inf

    @classmethod
    def make(cls, permits: int) -> Effect[Semaphore]:
        return _Sync(lambda: cls(permits))

    @property
    def available(self) -> Effect[int]:
        return _Sync(lambda: self._free)

    @property
    def _free(self) -> int:
        return self._permits - self._taken

    def take(self, n: int = 1) -> Effect[int]:
        """Wait for ``n`` permits and take them; succeeds with ``n``. Prefer
        ``with_permits``, which also gives them back."""

        # Interruptible throughout, as Effect's ``take``.
        return self._take_then(n, _as_is, lambda _: _Succeed(n))

    def take_scoped(self, n: int = 1) -> Effect[None, Never, Scope]:
        """Wait for ``n`` permits and hold them until the current scope
        closes. Only the wait is interruptible: once taken, the release is
        registered on the scope before anything can interrupt, so the
        permits always come back."""

        def body(restore: Restore) -> Effect[None, Never, Scope]:
            def with_scope(scope: CloseableScope) -> Effect[None]:
                return self._take_then(
                    n, restore, lambda _: scope.add_finalizer(lambda _exit: self.release(n))
                )

            return Scope().flat_map(with_scope)

        return uninterruptible_mask(body)

    def take_if_available(self, n: int = 1) -> Effect[bool]:
        """Take ``n`` permits if they are free now; never waits."""

        def attempt() -> bool:
            with self._lock:
                if self._free < n:
                    return False
                self._taken += n
                return True

        return _Sync(attempt)

    def release(self, n: int = 1) -> Effect[int]:
        """Give back ``n`` permits; succeeds with the number now free."""
        return _WithFiber(lambda _: _Succeed(self._release(n)))

    def release_all(self) -> Effect[int]:
        """Give back every taken permit; succeeds with the number now free."""
        return _WithFiber(lambda _: _Succeed(self._release(None)))

    def resize(self, permits: int) -> Effect[None]:
        """Change the total number of permits. Shrinking below what is taken
        makes takers wait until enough are given back."""

        def run(_: object) -> Effect[None]:
            with self._lock:
                self._permits = permits
                woken = self._wake_soon()
            _resume_all(woken)
            return _VOID

        return _WithFiber(run)

    def with_permits[A, E, R](self, eff: Effect[A, E, R], n: int = 1) -> Effect[A, E, R]:
        """Run ``eff`` holding ``n`` permits, releasing them however it ends.
        Only the wait is interruptible: once taken, the permits are guarded
        in the same step."""
        require_effect(eff, "eff")
        return self._with_permits(eff, n, None)

    def _with_permits[A, E, R](
        self, eff: Effect[A, E, R], n: int, trace: tuple[str, SpanOptions] | None
    ) -> Effect[A, E, R]:
        def body(restore: Restore) -> Effect[A, E, R]:
            def released(ex: Exit[A, E]) -> Effect[A, E]:
                # Effect's ``OnExit`` with no finalizer effect: the exit, an op.
                self._release(n)
                return _FromExit(ex)

            def acquired(fiber: Fiber[Any, Any]) -> Effect[A, E, R]:
                # Effect 4.2 pushes the finalizer in the acquisition step.
                restored = restore(eff)
                fiber._push(_OnExit(restored, released))
                return restored

            return _Take(self, n, restore, acquired, trace)

        return uninterruptible_mask(body)

    def with_permits_traced[A, E, R](
        self, eff: Effect[A, E, R], span_name: str, n: int = 1, **options: Unpack[SpanOptions]
    ) -> Effect[A, E, R]:
        """``with_permits``, tracing only the wait for the permits: a child
        span named ``span_name`` is made only if the request has to queue. It
        ends when the permits are taken or the wait is interrupted, and never
        wraps ``eff``, which runs in the caller's span."""
        require_effect(eff, "eff")
        return self._with_permits(eff, n, (span_name, options))

    def with_permits_if_available[A, E, R](
        self, eff: Effect[A, E, R], n: int = 1
    ) -> Effect[Option[A], E, R]:
        """Run ``eff`` holding ``n`` permits if they are free now (``Some``
        of its result); otherwise ``None`` without running it."""
        require_effect(eff, "eff")

        def body(restore: Restore) -> Effect[Option[A], E, R]:
            def acquire() -> Effect[Option[A], E, R]:
                with self._lock:
                    if self._free < n:
                        return _Succeed(None)
                    self._taken += n
                return restore(eff.map(Some)).ensuring(self.release(n))

            return _Suspend(acquire)

        return uninterruptible_mask(body)

    def _release(self, n: int | None) -> int:
        """Give back ``n`` permits, or all taken ones for ``None``."""
        with self._lock:
            self._taken -= self._taken if n is None else n
            woken = self._wake_soon()
            free = self._free
        _resume_all(woken)
        return free

    # --- waiting ---------------------------------------------------------------

    def _take_then[A, E, R](
        self, n: int, restore: Restore, then: Callable[[Fiber[Any, Any]], Effect[A, E, R]]
    ) -> Effect[A, E, R]:
        """Take ``n`` permits, then continue with ``then(fiber)`` in the same
        step; only the wait is wrapped in ``restore``."""

        return _Take(self, n, restore, then)

    def _queue(self, n: int) -> _Waiter:
        """A request for ``n`` permits, at the end of the queue. Call holding
        the lock."""
        waiter = _Waiter(n)
        self._waiters[waiter] = None
        self._smallest_request = min(self._smallest_request, n)
        return waiter

    def _first_available(self) -> _Waiter | None:
        """The first queued request that fits in the free permits."""
        free = self._free
        if free < self._smallest_request:
            return None
        return next((w for w in self._waiters if w.n <= free), None)

    def _park(self, waiter: _Waiter) -> Callable[[Callable[[Effect[None]], None]], None]:
        def register(resume: Callable[[Effect[None]], None]) -> None:
            # The fiber may have yielded since the last check, missing a wake.
            woken: list[_Resume] = []
            with self._lock:
                first = self._first_available()
                if first is not waiter:
                    waiter.resume = resume
                    waiter.fiber = current_fiber()
                    # That wake budgeted permits for this request. If a non-blocking
                    # caller took them since, pass the wake on to a request that still
                    # fits. One without a resume is running already and checks again.
                    if first is not None and first.resume is not None:
                        woken = self._wake_soon()
            if first is waiter:
                resume(WOKEN)
            _resume_all(woken)

        return register

    def _leave(self, waiter: _Waiter) -> list[_Resume]:
        """Take ``waiter`` out of the queue; the requests behind it may fit
        now. Call holding the lock; resume what it returns after."""
        waiter.resume = None
        if self._waiters.pop(waiter, _ABSENT) is _ABSENT:
            return []
        if not self._waiters:
            self._smallest_request = math.inf
        return self._wake_soon()

    def _covered(self, pick: Callable[[_Waiter], bool]) -> list[_Resume]:
        """Take the resumes of the queued requests the free permits cover that
        ``pick`` picks. A request already woken still counts against them,
        since it keeps its place until it takes its permits."""
        remaining = self._free
        found: list[_Resume] = []
        for waiter in self._waiters:
            if remaining < self._smallest_request:
                break
            if waiter.n > remaining:
                continue
            remaining -= waiter.n
            resume = waiter.resume
            if resume is not None and pick(waiter):
                waiter.resume = None
                found.append(resume)
        return found

    def _wake_soon(self) -> list[_Resume]:
        """Resume, in one scheduled task, every queued request of this run
        the free permits cover. Call holding the lock. Returns those of other
        runs, to resume once it is let go: their resumes go through their own
        runs, and this run may end before its task runs."""
        if not self._waiters:
            return []
        if current_fiber() is None:
            # No fiber runs here to wait for, as ``wake_soon``: now.
            return self._covered(lambda _: True)

        def wake() -> None:
            with self._lock:
                woken = self._covered(lambda _: True)
            _resume_all(woken)

        wake_soon(wake)
        return self._covered(lambda waiter: not of_this_run(waiter.fiber))


type _Resume = Callable[[Effect[None]], None]


def _resume_all(resumes: list[_Resume]) -> None:
    for resume in resumes:
        resume(WOKEN)


__all__ = ["Semaphore"]
