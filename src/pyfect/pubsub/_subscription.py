"""``Subscription[A]``: one subscriber's view of a ``PubSub``.

A subscription reads its replayed messages first, then what was published
after it subscribed. Once the hub has ended, a subscription that has read
everything gets the final message from every ``take`` (``take_up_to`` never
waits, so it gets nothing). Once unsubscribed (its scope closed, or the hub
shut down), every take is interrupted, but for one already woken with a
message, which gets it (Effect runs that take before the unsubscribe).

The subscription only gives ``A``s, so it is covariant (Effect's ``out
A``): its state is kept as ``Any`` and typed by the methods, and batches
are typed ``Sequence`` (they are lists), except ``take_all``'s non-empty tuple.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, Never, cast

from pyfect._core import (
    WOKEN,
    Effect,
    Frame,
    Step,
    _Callback,
    _FailCause,
    _Succeed,
    _Suspend,
    _Sync,
    _WithFiber,
)
from pyfect._non_empty import non_empty
from pyfect._primitives import _SuspendTake, deliver
from pyfect._waiters import unlocked
from pyfect.cause import Cause
from pyfect.cause import interrupt as interrupt_cause
from pyfect.exit import Failure, Success
from pyfect.pubsub._hub import Hub, Reader
from pyfect.pubsub._strategy import _FAILED, _RESERVED, Poller

if TYPE_CHECKING:
    from pyfect._fiber import Fiber


def _interrupt() -> Effect[Never]:
    return _WithFiber(lambda fiber: _FailCause(interrupt_cause(fiber.id)))


class Subscription[A]:
    """One subscriber's view of a ``PubSub``: take the messages published to it."""

    __slots__ = ("_hub", "_reader")

    def __init__(self, hub: Hub[Any], reader: Reader[Any]) -> None:
        self._hub = hub
        self._reader = reader

    def take(self) -> Effect[A]:
        """Wait for the next message."""
        return _SuspendTake(self._take_attempt)

    def _take_attempt(self) -> Effect[A]:
        reader = self._reader
        hub = self._hub
        with hub.lock:
            if reader.unsubscribed:
                return _interrupt()
            replayed = reader.replay.take()
            if replayed is not None:
                return _Succeed(replayed.value)
            polled = reader.poll_up_to(1)
            if polled:
                hub.on_empty_space()
                return _Succeed(polled[0])
            final = hub.final_for(reader)
            if final is not None:
                return _Succeed(final.value)
        return self._park(Success, self._take_attempt)

    def take_all(self) -> Effect[tuple[A, *tuple[A, ...]]]:
        """Wait for at least one message, then take every one there is
        (Effect's ``NonEmptyArray``)."""
        return _SuspendTake(self._take_all_attempt)

    def _take_all_attempt(self) -> Effect[tuple[A, *tuple[A, ...]]]:
        reader = self._reader
        hub = self._hub
        with hub.lock:
            if reader.unsubscribed:
                return _interrupt()
            polled = reader.poll_up_to(reader.backing.size())
            hub.on_empty_space()
            taken = reader.replay.take_all() + polled if reader.replay.remaining else polled
            if taken:
                return _Succeed(non_empty(taken[0], taken[1:]))
            final = hub.final_for(reader)
            if final is not None:
                return _Succeed((final.value,))
        return self._park(partial(_take_all_more, self), self._take_all_attempt)

    def take_up_to(self, n: int) -> Effect[Sequence[A]]:
        """Take up to ``n`` messages without waiting (none if ``n`` is 0 or
        less, or while other takes wait)."""
        return _SuspendTake(lambda: _take_batch(self, 0, max(n, 0), []))

    def take_between(self, minimum: int, maximum: int) -> Effect[Sequence[A]]:
        """Take at least ``minimum`` and at most ``maximum`` messages, waiting
        for the minimum, and then every other one there is up to the maximum.
        Nothing, at once, if ``maximum < minimum``."""
        low, high = max(minimum, 0), max(maximum, 0)
        if high < low:
            return _Sync(list[A])
        return _SuspendTake(lambda: _take_batch(self, low, high, []))

    def remaining(self) -> Effect[int]:
        """How many messages there are to take now."""

        def attempt() -> Effect[int]:
            count = self.remaining_unsafe()
            return _interrupt() if count is None else _Succeed(count)

        return _Suspend(attempt)

    def remaining_unsafe(self) -> int | None:
        """``remaining`` now; ``None`` once unsubscribed."""
        reader = self._reader
        with self._hub.lock:
            if reader.unsubscribed:
                return None
            return reader.backing.size() + reader.replay.remaining

    def _park[X](
        self, then: Callable[[A], Success[X] | Effect[X]], again: Callable[[], Effect[X]]
    ) -> Effect[X]:
        """Wait behind the takes already parked (Effect's ``pollForItem``).
        Given a message, go on with ``then(message)``, called holding the hub's
        lock; woken without one (the hub ended), look again with ``again()``."""
        reader = self._reader
        hub = self._hub
        pollers = reader.pollers
        poller = Poller(pollers)
        lock = hub.lock

        def register(resume: Callable[[Effect[None]], None]) -> Effect[None] | None:
            with lock:
                if reader.unsubscribed or hub.final_for(reader) is not None:
                    resume(_VOID)
                    return None
                # Woken holding the hub's lock, which it lets go meanwhile. The
                # message waits in the subscription (``_Collect``), so an interrupt
                # reaching the take first still wins.
                poller._wake = lambda: unlocked(lock, [lambda: resume(WOKEN)])
                subscribers = hub.subscribers
                if reader.backing not in subscribers:
                    subscribers[reader.backing] = pollers
                pollers.append(poller)
                hub.strategy.complete_pollers_unsafe(
                    hub.atomic, subscribers, reader.backing, pollers
                )
            return _Sync(lambda: self._leave(poller))

        def run(fiber: Fiber[Any, Any]) -> Effect[None]:
            fiber._push(_Collect(hub, reader, poller, then, again))
            return _Callback(register, self)

        return cast("Effect[X]", _WithFiber(run))

    def _leave(self, poller: Poller[Any]) -> None:
        with self._hub.lock:
            self._reader.pollers._remove(poller)


_VOID: Effect[None] = _Succeed(None)


class _Collect[A, X](Frame):
    """Below a parked take. Given a message, collect it in this same step,
    so no interrupt can land between collecting and returning it. Failing
    before that (interrupted while parked, or given a message and
    interrupted before collecting), give the message back to the
    subscription for the next take."""

    __slots__ = ("again", "hub", "poller", "reader", "then")

    def __init__(
        self,
        hub: Hub[A],
        reader: Reader[A],
        poller: Poller[A],
        then: Callable[[A], Success[X] | Effect[X]],
        again: Callable[[], Effect[X]],
    ) -> None:
        self.hub = hub
        self.reader = reader
        self.poller = poller
        self.then = then
        self.again = again

    def _on_success(self, value: Any, fiber: Fiber[Any, Any]) -> Step:
        poller = self.poller
        with self.hub.lock:
            state = poller._finish()
            if state == _RESERVED:
                return deliver(self.then(self.reader.pollers._collect()), fiber)
        if state == _FAILED:
            return Failure(cast("Cause[Any]", poller._cause))
        return deliver(self.again(), fiber)

    def _on_failure(self, cause: Cause[Any], fiber: Fiber[Any, Any]) -> Step:
        hub = self.hub
        with hub.lock:
            if self.poller._finish() == _RESERVED:
                reader = self.reader
                reader.pollers._release()
                hub.strategy.complete_pollers_unsafe(
                    hub.atomic, hub.subscribers, reader.backing, reader.pollers
                )
        return Failure(cause)


# Not methods: one taking an ``A`` would make ``Subscription`` invariant.


def _take_all_more[A](subscription: Subscription[A], first: A) -> Success[tuple[A, *tuple[A, ...]]]:
    reader = subscription._reader
    rest = reader.poll_up_to(reader.backing.size())
    subscription._hub.on_empty_space()
    return Success(non_empty(first, rest))


def _take_batch[A](
    subscription: Subscription[A], low: int, high: int, taken: list[A]
) -> Effect[list[A]]:
    """Add to ``taken`` what there is, up to ``high`` messages in all, and
    wait for more while it has fewer than ``low`` (Effect's ``takeBatch``)."""
    hub = subscription._hub
    again = partial(_take_batch, subscription, low, high, taken)
    with hub.lock:
        if subscription._reader.unsubscribed:
            return _interrupt()
        before = len(taken)
        _take_more(subscription, high, taken)
        final = hub.final_for(subscription._reader)
        if len(taken) == before and final is not None:
            taken.extend([final.value] * (low - before))
        if len(taken) >= low:
            return _Succeed(taken)
        if len(taken) > before:
            # Taking them may have let waiting publishes in.
            return _SuspendTake(again)

    def given(message: A) -> Success[list[A]] | Effect[list[A]]:
        taken.append(message)
        _take_more(subscription, high, taken)
        return Success(taken) if len(taken) >= low else _SuspendTake(again)

    return subscription._park(given, again)


def _take_more[A](subscription: Subscription[A], high: int, taken: list[A]) -> None:
    reader = subscription._reader
    taken += reader.replay.take_n(high - len(taken))
    taken += reader.poll_up_to(high - len(taken))
    subscription._hub.on_empty_space()
