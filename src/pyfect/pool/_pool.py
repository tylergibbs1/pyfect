"""``Pool[A, E]``: borrow, invalidate and reserve pooled items."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import math
from collections.abc import Callable, Generator
from typing import Any, Final, Literal, Never, overload

from pyfect._core import (
    Effect,
    Frame,
    Restore,
    Step,
    _Callback,
    _FailCause,
    _FlatMap,
    _FromExit,
    _Gen,
    _Locally,
    _SetInterruptible,
    _Succeed,
    _Suspend,
    _Sync,
    _WithFiber,
    uninterruptible_mask,
)
from pyfect._effect_args import require_effect
from pyfect._fiber import Fiber, current_fiber
from pyfect._fiber_all import interrupt_for_close
from pyfect._interrupt_reason import closed
from pyfect._root import new_root, start_root
from pyfect._unsubscripted import Unsubscripted
from pyfect.cause import Cause
from pyfect.cause import interrupt as interrupt_cause
from pyfect.clock import Clock, ClockService
from pyfect.context import Context
from pyfect.duration import Input as DurationInput
from pyfect.duration import from_input_unsafe
from pyfect.exit import Exit, Failure, Success, as_void_all
from pyfect.logger._log import log_unhandled
from pyfect.pool._state import PoolConfig, PoolItem, PoolState, PoolStats, Strategy
from pyfect.pool._waiters import Waiter
from pyfect.scheduler import Scheduler
from pyfect.scope import CloseableScope, Scope, acquire_release, fork_in
from pyfect.semaphore import Semaphore

_VOID: Final[Effect[None]] = _Succeed(None)

type TimeToLiveStrategy = Literal["creation", "usage"]

# Hands a borrower an item it may use: ``(item, value, fiber, restore)``.
type _Lease[A, E, X, R] = Callable[[PoolItem[A, E], A, Fiber[Any, Any], Restore], Effect[X, Any, R]]


class Pool[A = Unsubscripted, E = Never]:
    """Items acquired with a scoped effect and lent to fibers. Make one with
    ``Pool.make`` / ``make_with_ttl`` / ``make_with_strategy`` inside a
    scope; closing that scope shuts the pool down, waiting for borrowed
    items to come back before releasing everything."""

    __slots__ = ("_acquire", "_clock", "_context", "_owner", "config", "state")

    def __init__(
        self,
        acquire: Effect[A, E, Any],
        context: Context,
        clock: ClockService,
        config: PoolConfig[A, E],
        state: PoolState[A, E],
        *,
        owner: Scheduler,
    ) -> None:
        self._acquire = acquire
        self._context = context
        self._clock = clock
        self.config = config
        self.state = state
        # The run that made the pool, which lives as long as its scope:
        # the pool's own fibers (resizes, cleanups) run on it.
        self._owner = owner

    # --- constructors ---------------------------------------------------------

    @overload
    @classmethod
    def make[T, X = Never, R = Never](
        cls: type[Pool[Unsubscripted, Any]],
        acquire: Effect[T, X, R],
        *,
        size: int,
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]: ...
    @overload
    @classmethod
    def make[R = Never](
        cls,
        acquire: Effect[A, E, R],
        *,
        size: int,
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[A, E], Never, Scope | R]: ...
    @classmethod
    def make[T, X = Never, R = Never](
        cls,
        acquire: Effect[T, X, R],
        *,
        size: int,
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]:
        """A pool of ``size`` items, acquired in the background at once.
        Each item serves up to ``concurrency`` borrowers at a time."""
        return Pool.make_with_strategy(
            acquire,
            min=size,
            max=size,
            strategy=_NOOP,
            concurrency=concurrency,
            target_utilization=target_utilization,
        )

    @overload
    @classmethod
    def make_with_ttl[T, X = Never, R = Never](
        cls: type[Pool[Unsubscripted, Any]],
        acquire: Effect[T, X, R],
        *,
        min: int,
        max: int,
        time_to_live: DurationInput,
        time_to_live_strategy: TimeToLiveStrategy = "usage",
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]: ...
    @overload
    @classmethod
    def make_with_ttl[R = Never](
        cls,
        acquire: Effect[A, E, R],
        *,
        min: int,
        max: int,
        time_to_live: DurationInput,
        time_to_live_strategy: TimeToLiveStrategy = "usage",
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[A, E], Never, Scope | R]: ...
    @classmethod
    def make_with_ttl[T, X = Never, R = Never](
        cls,
        acquire: Effect[T, X, R],
        *,
        min: int,
        max: int,
        time_to_live: DurationInput,
        time_to_live_strategy: TimeToLiveStrategy = "usage",
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]:
        """A pool between ``min`` and ``max`` items, growing with demand.
        With ``"usage"``, items above ``min`` are released once they have
        been idle for ``time_to_live``. With ``"creation"``, every item,
        ``min``'s too, is replaced once it has been alive that long; a
        borrowed one is released when it comes back."""
        from pyfect.pool._ttl import creation_ttl, usage_ttl

        require_effect(acquire, "acquire")
        ttl = from_input_unsafe(time_to_live)
        make_strategy = creation_ttl if time_to_live_strategy == "creation" else usage_ttl
        strategy: Effect[Strategy[T, X]] = make_strategy(ttl)
        return strategy.flat_map(
            lambda s: Pool.make_with_strategy(
                acquire,
                min=min,
                max=max,
                strategy=s,
                concurrency=concurrency,
                target_utilization=target_utilization,
            )
        )

    @overload
    @classmethod
    def make_with_strategy[T, X = Never, R = Never](
        cls: type[Pool[Unsubscripted, Any]],
        acquire: Effect[T, X, R],
        *,
        min: int,
        max: int,
        strategy: Strategy[T, X],
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]: ...
    @overload
    @classmethod
    def make_with_strategy[R = Never](
        cls,
        acquire: Effect[A, E, R],
        *,
        min: int,
        max: int,
        strategy: Strategy[A, E],
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[A, E], Never, Scope | R]: ...
    @classmethod
    def make_with_strategy[T, X = Never, R = Never](
        cls,
        acquire: Effect[T, X, R],
        *,
        min: int,
        max: int,
        strategy: Strategy[T, X],
        concurrency: int = 1,
        target_utilization: float = 1.0,
    ) -> Effect[Pool[T, X], Never, Scope | R]:
        """A pool between ``min`` and ``max`` items, resized by
        ``strategy``."""
        require_effect(acquire, "acquire")
        bounds = (min, max)

        def body(restore: Restore) -> Effect[Pool[T, X]]:
            def with_fiber(fiber: Fiber[Any, Any]) -> Effect[Pool[T, X]]:
                context = fiber._context
                # A child scope keeps the pool usable in later finalizers of the outer scope.
                scope = context.get_unsafe(Scope).fork_unsafe()
                config = PoolConfig(
                    acquire=_Locally(acquire, context.merge),
                    concurrency=concurrency,
                    is_fixed=bounds[0] == bounds[1],
                    min_size=bounds[0],
                    max_size=bounds[1],
                    strategy=strategy,
                    target_utilization=_clamp(target_utilization, 0.1, 1.0),
                )
                state: PoolState[T, X] = PoolState(scope, Semaphore(1))
                clock = context.lookup(Clock)[1]
                pool = Pool(acquire, context, clock, config, state, owner=fiber._run_scheduler)
                return _Gen(lambda: pool._start(scope, restore))

            return _WithFiber(with_fiber)

        return uninterruptible_mask(body)

    def _start(
        self, scope: CloseableScope, restore: Restore
    ) -> Generator[Effect[Any, Any, Any], Any, Pool[A, E]]:
        yield from scope.add_finalizer(lambda _: self._shutdown())
        if self.config.min_size > 0:
            resizing = yield from restore(self._resize()).fork_daemon(start_immediately=True)
            yield from scope.add_finalizer(lambda _: interrupt_for_close(resizing))
        if self.config.strategy is not _NOOP:
            running = yield from restore(self.config.strategy.run(self)).fork_daemon()
            yield from scope.add_finalizer(lambda _: interrupt_for_close(running))
        return self

    # --- borrowing ------------------------------------------------------------

    def get(self) -> Effect[A, E, Scope]:
        """Borrow an item until the current scope closes, waiting for one
        if none is free. Fails with the acquisition's error if acquiring
        the item failed; interrupted once the pool is shutting down."""

        def body(fiber: Fiber[Any, Any]) -> Effect[A, E, Scope]:
            with self.state.lock:
                fast = self._fast_item()
            if fast is not None:
                item, value = fast
                return self._lease_scoped(item, value, fiber)
            return self._get_slow(
                lambda item, value, fiber, _restore: self._lease_scoped(item, value, fiber)
            )

        return _WithFiber(body)

    def use[B, E2 = Never, R2 = Never](
        self, f: Callable[[A], Effect[B, E2, R2]]
    ) -> Effect[B, E | E2, R2]:
        """Borrow an item for as long as ``f(item)`` runs."""

        def body(fiber: Fiber[Any, Any]) -> Effect[B, E | E2, R2]:
            with self.state.lock:
                fast = self._fast_item()
            if fast is not None:
                item, value = fast
                return self._use_item(item, value, f, fiber, None)
            return self._get_slow(
                lambda item, value, fiber, restore: self._use_item(item, value, f, fiber, restore)
            )

        return _WithFiber(body)

    def invalidate(self, item: A) -> Effect[None]:
        """Release ``item`` once nobody borrows it, and acquire a
        replacement. The item is found by identity (``is``), as Effect's
        ``===``."""

        def body() -> Effect[None]:
            with self.state.lock:
                if self.state.is_shutting_down:
                    return _VOID
                pool_item = self._find(item)
                if pool_item is None:
                    return _VOID
                pool_item.disable_reclaim = True
            return self._invalidate_item(pool_item)

        return _Suspend(body)

    def reserve(self, item: A) -> Effect[None, Never, Scope]:
        """Keep ``item`` from new borrowers until the current scope closes,
        counting it as fully used, without extending existing leases. A
        no-op when each item serves one borrower. The item is found by
        identity (``is``)."""
        state = self.state
        concurrency = self.config.concurrency

        def take() -> Effect[PoolItem[A, E] | None]:
            if concurrency == 1:
                return _Succeed(None)
            with state.lock:
                pool_item = self._find(item)
                # An invalidated item is already out of circulation.
                if pool_item is None or pool_item in state.invalidated:
                    return _Succeed(None)
                if pool_item.reservations == 0:
                    state.usage += concurrency - pool_item.ref_count
                pool_item.reservations += 1
                state._remove_available(pool_item)
                # Borrowers already queued sized the pool for the capacity this
                # just removed, and nothing else grows it while they sleep.
                grow = self._request_resize() if state.waiters else None
            return _Succeed(pool_item) if grow is None else grow.as_(pool_item)

        def give_back(pool_item: PoolItem[A, E] | None) -> Effect[None]:
            def run(fiber: Fiber[Any, Any]) -> Effect[None]:
                if pool_item is None:
                    return _VOID
                with state.lock:
                    # Invalidating the item already ended its reservations.
                    if pool_item.reservations == 0:
                        return _VOID
                    if pool_item.reservations > 1:
                        pool_item.reservations -= 1
                        return _VOID
                    self._end_reservation(pool_item)
                    if not state.is_shutting_down and pool_item.ref_count < concurrency:
                        state._add_available_front(pool_item)
                        self._wake_waiters(fiber, concurrency - pool_item.ref_count)
                return _VOID

            return _WithFiber(run)

        return acquire_release(_Suspend(take), lambda pool_item, _: give_back(pool_item)).as_void()

    def stats(self) -> Effect[PoolStats]:
        """A snapshot of how many items are idle, in use or being acquired and
        how many borrowers wait. An item is used while it has a borrower or a
        reservation; a failed acquisition is not counted. ``acquiring`` counts
        acquisitions from their start until they exit, whether or not a
        borrower waits on them (queued ones that have not started, and
        reclaimed items, do not count). An invalidated item counts as used
        until its last borrower returns it, so ``idle + used + acquiring`` can
        briefly exceed ``max``."""

        def snapshot() -> PoolStats:
            state = self.state
            idle = used = 0
            with state.lock:
                for item in state.items:
                    if not isinstance(item.exit, Success):
                        continue
                    if item.ref_count > 0 or item.reservations > 0:
                        used += 1
                    else:
                        idle += 1
                pending = state.waiters.sleeping
                acquiring = state._acquiring
            return PoolStats(
                idle=idle,
                used=used,
                acquiring=acquiring,
                pending=pending,
                min=self.config.min_size,
                max=self.config.max_size,
            )

        return _Sync(snapshot)

    def _find(self, value: A) -> PoolItem[A, E] | None:
        """The pool item holding ``value`` itself; an equal value is another
        item. Call holding the lock."""
        for pool_item in self.state.items:
            if isinstance(pool_item.exit, Success) and pool_item.exit.value is value:
                return pool_item
        return None

    # --- leases ---------------------------------------------------------------

    def _fast_item(self) -> tuple[PoolItem[A, E], A] | None:
        """The item a borrower takes without waiting, counted in ``usage``
        and leased, if one is free, nobody waits and the pool need not grow
        first. Call holding the lock."""
        state = self.state
        head = state.available_head
        if state.is_shutting_down or state.waiters or head is None:
            return None
        if not isinstance(head.exit, Success):
            return None
        state.usage += 1
        if self.config.is_fixed or self._target_size() <= self._active_size():
            self._bookkeep(head)
            return head, head.exit.value
        state.usage -= 1
        return None

    def _bookkeep(self, item: PoolItem[A, E]) -> None:
        """Count a lease of ``item``. Call holding the lock."""
        item.ref_count += 1
        if item.ref_count >= self.config.concurrency:
            self.state._remove_available(item)

    def _lease_scoped(self, item: PoolItem[A, E], value: A, fiber: Fiber[Any, Any]) -> Effect[A]:
        """Hand out ``item``, leased already."""
        scope = fiber._context.get_unsafe(Scope)
        if scope.is_closed:
            fiber._push(_Release(self._release_item(item)))
        else:
            scope._add(object(), lambda _: self._release_item(item))
        return _Succeed(value)

    def _use_item[B, E2, R2](
        self,
        item: PoolItem[A, E],
        value: A,
        f: Callable[[A], Effect[B, E2, R2]],
        fiber: Fiber[Any, Any],
        restore: Restore | None,
    ) -> Effect[B, E2, R2]:
        # The lease is counted: install its release in the same step.
        fiber._push(_Release(self._release_item(item)))
        body: Effect[B, E2, R2] = _Suspend(lambda: f(value))
        return body if restore is None else restore(body)

    def _get_slow[X, R](self, lease: _Lease[A, E, X, R]) -> Effect[X, Any, R]:
        def body(restore: Restore) -> Effect[X, Any, R]:
            with self.state.lock:
                self.state.usage += 1
            return _SlowGet(self, lease, restore).loop()

        return uninterruptible_mask(body)

    def _wait_for_item(self, waiter: Waiter) -> Effect[None, Any]:
        state = self.state

        def register(resume: Callable[[Effect[None, Any]], None]) -> Effect[None] | None:
            now: Effect[None, Any] | None = None
            with state.lock:
                if state.is_shutting_down or (
                    state.waiters.is_next(waiter) and state._first_healthy_available() is not None
                ):
                    now = _VOID
                elif waiter.seen_failures != state._failures:
                    # An acquisition failed since the last check: take the kept
                    # failure, or check the pool again.
                    failed = state._take_failure_after(waiter.seen_failures)
                    now = _VOID if failed is None else _FailCause(failed.cause)
                else:
                    state.waiters.park(waiter, resume, current_fiber())
            if now is not None:
                resume(now)
                return None
            return _Sync(lambda: self._cancel(waiter))

        return _Callback(register, self)

    def _cancel(self, waiter: Waiter) -> None:
        with self.state.lock:
            self.state.waiters.cancel(waiter)

    def _release_item(self, item: PoolItem[A, E]) -> Effect[None]:
        def run(fiber: Fiber[Any, Any]) -> Effect[None]:
            state = self.state
            with state.lock:
                item.ref_count -= 1
                # A reserved item counts as fully used until the reservation ends.
                if not item.reservations:
                    state.usage -= 1
                if item.ref_count == 0:
                    item.idle_since = self._clock.now_nanos_unsafe()
                if item in state.invalidated:
                    return self._invalidate_item(item)
                # Every release frees one slot, so it admits one waiter.
                if item.ref_count < self.config.concurrency:
                    state._add_available_front(item)
                    self._wake_waiters(fiber, 1)
                return _VOID

        return _WithFiber(run)

    def _end_reservation(self, item: PoolItem[A, E]) -> None:
        """Leave only the item's open leases counted in ``usage``. Call holding the lock."""
        if item.reservations:
            item.reservations = 0
            self.state.usage -= self.config.concurrency - item.ref_count

    def _wake_waiters(self, fiber: Fiber[Any, Any], count: int) -> None:
        """Call holding the lock."""
        state = self.state
        state.waiters.wake(fiber.dispatcher(), count, self._has_available)

    def _leave_line(self, fiber: Fiber[Any, Any], waiter: Waiter) -> None:
        """Call holding the lock, done with any item ``waiter`` takes: it may be let go."""
        self.state.waiters.leave(waiter, fiber.dispatcher(), self._has_available)

    def _has_available(self) -> bool:
        return self.state.available_head is not None

    # --- sizing ---------------------------------------------------------------

    def _target_size(self) -> float:
        """Effect's ``targetSize``; ``max_size`` wins over ``min_size``. A
        concurrency of 0 divides as JavaScript does: to Infinity, or to NaN
        with no usage."""
        if self.state.is_shutting_down:
            return 0
        config = self.config
        if config.is_fixed:
            return config.min_size
        utilization = self.state.usage / config.target_utilization
        if config.concurrency == 0:
            return config.max_size if utilization > 0 else math.nan
        target = math.ceil(utilization / config.concurrency)
        return min(max(config.min_size, target), config.max_size)

    def _active_size(self) -> int:
        return len(self.state.items) - len(self.state.invalidated)

    def _invalidate_item(self, item: PoolItem[A, E]) -> Effect[None]:
        state = self.state

        def body() -> Effect[None]:
            resize = self._fork(self._resize().interruptible(), start_immediately=True).as_void()
            with state.lock:
                if item not in state.items:
                    return _VOID
                # The item is never reused, so it no longer needs to be held back.
                self._end_reservation(item)
                if item.ref_count == 0:
                    state._remove(item)
                    return item.finalizer.and_then(resize)
                # An invalidated item stops counting towards the active size,
                # so the pool tops itself up now: borrowers already queued
                # would otherwise wait for an item that is never coming back.
                state.invalidated[item] = None
                state._remove_available(item)
                return resize

        return state._releasing.during(_Suspend(body))

    def _fork(self, eff: Effect[None], *, start_immediately: bool = False) -> Effect[Any]:
        """Fork ``eff`` into the pool's scope on the run that made the pool.
        A borrower's run may end while it runs, or before a wake-up it
        waits for (a resize waits for the resize permit) reaches it."""

        def body(fiber: Fiber[Any, Any]) -> Effect[Any]:
            if fiber._run_scheduler is self._owner:
                return fork_in(eff, self.state.scope, start_immediately=start_immediately)
            background: Fiber[None, Never] = new_root(self._owner, fiber._context)
            start_root(background, eff)
            background.run_in(self.state.scope)
            return _Succeed(background)

        return _WithFiber(body)

    def _resize(self, failures: int | None = None) -> Effect[None]:
        """Grow the pool to its target. ``failures`` is the failure count when a
        borrower asked for this resize; startup and invalidation refills omit it."""
        return self.state.resize_semaphore.with_permits(self._resize_loop(failures))

    def _request_resize(self) -> Effect[Any] | None:
        """Fork a resize for the borrowers waiting on the pool; ``None`` when it
        need not grow, or a pending resize has yet to read the target and so will
        count them (a running one may not). Call holding the lock, and run the
        effect once it is let go."""
        state = self.state
        if state._resize_pending or self._target_size() <= self._active_size():
            return None
        state._resize_pending = True
        return self._fork(self._resize(state._failures).interruptible())

    def _resize_loop(self, failures: int | None) -> Effect[None]:
        def body() -> Effect[None]:
            state = self.state
            with state.lock:
                # The target read here counts every borrower so far.
                state._resize_pending = False
                active = self._active_size()
                target = self._target_size()
                seen = state._failures
                # After a failure, stop unless a borrower is asleep to take the
                # next result. The bump makes a borrower that relied on this
                # resize, but has not slept yet, check the pool again.
                if (
                    not math.isnan(target)
                    and active < target
                    and failures is not None
                    and state._failures != failures
                    and state.waiters.first_sleeping() is None
                ):
                    state._failures += 1
                    return _VOID
            if math.isnan(target):
                # Effect's loop acquires nothing and goes round for good here,
                # holding the resize permit until it is interrupted.
                return _Callback(lambda _: None)
            if active >= target:
                return _VOID
            to_acquire = int(target - active)
            acquire_one = self._acquire_one()
            batch: Effect[Any] = (
                acquire_one
                if to_acquire == 1
                else acquire_one.replicate_effect(to_acquire, concurrency=to_acquire)
            )
            return batch.and_then(self._resize_loop(seen))

        return _Suspend(body)

    def _acquire_one(self) -> Effect[PoolItem[A, E]]:
        """One item, reclaimed or acquired. Waiters are woken as each item
        arrives, not once the whole batch is in."""
        strategy = self.config.strategy
        state = self.state

        def rejoin(item: PoolItem[A, E] | None) -> Effect[PoolItem[A, E]]:
            if item is None:
                return self._allocate()
            # A reclaimed item rejoins circulation like a released one.
            with state.lock:
                if item in state.items and item not in state.invalidated:
                    state._add_available_front(item)
            return _Succeed(item)

        item = self._allocate() if strategy is _NOOP else strategy.reclaim(self).flat_map(rejoin)

        def wake(fiber: Fiber[Any, Any], item: PoolItem[A, E]) -> Effect[None]:
            # A new item serves as many waiters as it has slots; ``_track``
            # handed on a failure.
            if isinstance(item.exit, Success):
                with self.state.lock:
                    self._wake_waiters(fiber, self.config.concurrency)
            return _VOID

        return item.tap(lambda i: _WithFiber(lambda fiber: wake(fiber, i)))

    def _allocate(self) -> Effect[PoolItem[A, E]]:
        def body(restore: Restore, fiber: Fiber[Any, Any]) -> Effect[PoolItem[A, E]]:
            scope = CloseableScope()
            context = self._context.add(Scope, scope)
            acquire: Effect[A, E] = _Locally(self._acquire, lambda _: context)
            acquisition = _Acquisition(self.state)
            # Only the acquire is interruptible: ``_track`` claims the item
            # (puts it in the pool), so its result must reach ``on_exit``
            # without a pause in which an interrupt closes the item's scope.
            acquired = restore(acquire.exit()).flat_map(
                lambda ex: self._track(ex, scope, fiber, acquisition)
            )

            def settle(ex: Exit[PoolItem[A, E], Never]) -> Effect[None]:
                acquisition.end()
                return scope.close(ex) if isinstance(ex, Failure) else _VOID

            return acquired.on_exit(settle)

        return uninterruptible_mask(lambda restore: _WithFiber(lambda fiber: body(restore, fiber)))

    def _track(
        self,
        ex: Exit[A, E],
        scope: CloseableScope,
        fiber: Fiber[Any, Any],
        acquisition: _Acquisition,
    ) -> Effect[PoolItem[A, E]]:
        state = self.state
        strategy = self.config.strategy
        item = PoolItem(
            ex,
            scope.close(ex).catch_cause(_report_finalizer_failure),
            self._clock.now_nanos_unsafe(),
            self._release_item,
        )

        def on_acquire() -> Effect[None]:
            # A borrower may have removed the item before this runs.
            return strategy.on_acquire(item) if item in state.items else _VOID

        # The acquisition ends where its item (or failure) is published, under one lock.
        if isinstance(ex, Success):
            with state.lock:
                acquisition.end_holding_lock()
                state.items[item] = None
                state._add_available(item)
            return _Succeed(item) if strategy is _NOOP else _Suspend(on_acquire).as_(item)
        # Hand a waiting borrower its own failure; otherwise keep the slot.
        with state.lock:
            acquisition.end_holding_lock()
            state._failures += 1
            waiter = state._failure_recipient()
            if waiter is not None:
                handed = waiter.take(_FailCause(ex.cause))
            else:
                handed = None
                item.failed_at = state._failures
                state.items[item] = None
                state._add_available(item)
                # Wake one sleeper to take or replace the failure: wakes from a
                # healthy item beside it may not reach that sleeper.
                self._wake_waiters(fiber, 1)
        if handed is not None:
            handed()
        # Cleanup must not delay a replacement acquisition.
        cleanup = item.finalizer.and_then(_Suspend(on_acquire))
        return self._fork(cleanup, start_immediately=True).as_(item)

    # --- shutdown -------------------------------------------------------------

    def _shutdown(self) -> Effect[None]:
        def body() -> Generator[Effect[Any, Any, Any], Any]:
            state = self.state
            with state.lock:
                if state.is_shutting_down:
                    return
                state.is_shutting_down = True
                items = list(state.items)
            releasing = state._releasing
            # A release fails only when logging its failure does. That is reported at the
            # end, so it skips neither the other items nor the wait.
            exits: list[Exit[None, Never]] = []
            for item in items:
                with state.lock:
                    borrowed = item.ref_count > 0
                    if borrowed:
                        item.finalizer = releasing.expected(item.finalizer)
                        state.invalidated[item] = None
                    else:
                        state._remove(item)
                if borrowed:
                    yield from releasing.expect()
                else:
                    exits.append((yield from item.finalizer.exit()))
            with state.lock:
                state.waiters.release_all()
            yield from releasing.wait_all()
            yield from _FromExit(as_void_all(exits))

        return _Gen(body)


class _Acquisition:
    """One started acquisition, counted in ``PoolState._acquiring`` until it ends:
    when its item or failure is published, or when it exits otherwise."""

    __slots__ = ("counted", "state")

    def __init__(self, state: PoolState[Any, Any]) -> None:
        self.state = state
        with state.lock:
            state._acquiring += 1
        self.counted = True

    def end_holding_lock(self) -> None:
        if self.counted:
            self.counted = False
            self.state._acquiring -= 1

    def end(self) -> None:
        with self.state.lock:
            self.end_holding_lock()


class _SlowGet[A, E, X, R]:
    """A borrower that found no free item: grows the pool, waits, retries."""

    __slots__ = ("lease", "pool", "restore", "waiter")

    def __init__(self, pool: Pool[A, E], lease: _Lease[A, E, X, R], restore: Restore) -> None:
        self.pool = pool
        self.lease = lease
        self.restore = restore
        self.waiter = Waiter()

    def loop(self) -> Effect[X, Any, R]:
        return _WithFiber(self._grow)

    def _again(self, _: object) -> Effect[X, Any, R]:
        return _WithFiber(self._grow)

    def _wait(self) -> Effect[X, Any, R]:
        return (
            self.restore(self.pool._wait_for_item(self.waiter))
            .on_error(self._on_wait_error)
            .flat_map(self._again)
        )

    def _on_wait_error(self, _: object) -> Effect[None]:
        return _WithFiber(self._leave)

    def _leave(self, fiber: Fiber[Any, Any]) -> Effect[None]:
        pool = self.pool
        state = pool.state
        with state.lock:
            state.usage -= 1
            pool._leave_line(fiber, self.waiter)
        return _VOID

    def _attempt(self, fiber: Fiber[Any, Any]) -> Effect[X, Any, R]:
        pool = self.pool
        state = pool.state
        waiter = self.waiter
        with state.lock:
            if state.is_shutting_down:
                state.usage -= 1
                return _FailCause(interrupt_cause(fiber.id).annotate(closed("Pool")))
            # A borrower that has not waited yet queues behind those already
            # waiting, who keep their place until they take an item.
            if state.waiters and waiter not in state.waiters:
                return self._wait()
            # Replace failed slots only when the pool cannot grow.
            item = state._first_healthy_available()
            if item is None and pool._target_size() <= pool._active_size():
                item = state.available_head
            if item is None:
                return self._wait()
            ex = item.exit
            if isinstance(ex, Failure):
                # A failure kept since the last check is this borrower's:
                # waiting hands it over.
                if waiter.seen_failures != state._failures:
                    return self._wait()
                state._remove(item)
                return self.loop()
            pool._bookkeep(item)
            pool._leave_line(fiber, waiter)
        return self.lease(item, ex.value, fiber, self.restore)

    def _grow(self, fiber: Fiber[Any, Any]) -> Effect[X, Any, R]:
        pool = self.pool
        state = pool.state
        with state.lock:
            if state.is_shutting_down:
                state.usage -= 1
                return _FailCause(interrupt_cause(fiber.id).annotate(closed("Pool")))
            self.waiter.seen_failures = state._failures
            resize = pool._request_resize()
        attempt = _WithFiber(self._attempt)
        return attempt if resize is None else resize.and_then(attempt)


class _Release(Frame):
    """Below a lease's body: returns the item however the body ends. The
    release runs uninterruptibly, then the borrower ends as its body did."""

    __slots__ = ("release",)

    def __init__(self, release: Effect[None]) -> None:
        self.release = release

    def _on_success(self, value: Any, fiber: Fiber[Any, Any]) -> Step:
        return self._run(Success(value), fiber)

    def _on_failure(self, cause: Cause[Any], fiber: Fiber[Any, Any]) -> Step:
        return self._run(Failure(cause), fiber)

    def _run(self, ex: Exit[Any, Any], fiber: Fiber[Any, Any]) -> Step:
        # Stepped here, not returned: an interrupted fiber would turn a
        # returned effect into a failure before it could run.
        return _SetInterruptible(_FlatMap(self.release, lambda _: _FromExit(ex)), False)._step(
            fiber
        )


def _report_finalizer_failure(cause: Cause[Any]) -> Effect[None]:
    return log_unhandled("Unhandled error in pool finalizer", cause)


def _clamp[N: (int, float)](value: N, low: N, high: N) -> N:
    return low if value < low else min(value, high)


def _noop_run(_: Pool[Any, Any]) -> Effect[None]:
    return _VOID


def _noop_on_acquire(_: PoolItem[Any, Any]) -> Effect[None]:
    return _VOID


def _noop_reclaim(_: Pool[Any, Any]) -> Effect[PoolItem[Any, Any] | None]:
    return _Succeed(None)


_NOOP: Final[Strategy[Any, Any]] = Strategy(_noop_run, _noop_on_acquire, _noop_reclaim)
