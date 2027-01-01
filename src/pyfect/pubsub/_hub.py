"""The state a ``PubSub`` shares with its subscriptions.

The hub's ``Strategy`` decides what a publish that does not fit does and
gives stored messages to parked takes (see ``_strategy.py``). As in Effect,
the takes parked on a subscription are served in the order they parked, a
message published while one waits is given to it at once (so it no longer
takes room in the store), and a take that does not wait never reads past a
parked one.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from pyfect._core import Effect, _FailCause, _Succeed
from pyfect._run_all import run_all
from pyfect._waiters import WaitList
from pyfect.cause import interrupt as interrupt_cause
from pyfect.exit import Failure
from pyfect.option import Option, Some
from pyfect.pubsub._atomic import Atomic, BackingSubscription
from pyfect.pubsub._replay import ReplayWindow
from pyfect.pubsub._strategies import BackPressureStrategy
from pyfect.pubsub._strategy import Pollers, Strategy, Subscribers
from pyfect.scope import CloseableScope

_FALSE: Effect[bool] = _Succeed(False)


@dataclass(eq=False, slots=True)
class Reader[A]:
    """One subscription's state."""

    backing: BackingSubscription[A]
    replay: ReplayWindow[A]
    pollers: Pollers[A]
    unsubscribed: bool = False
    # What a woken batch take still reads once unsubscribed (Effect runs a
    # woken take before the unsubscribe goes on).
    leftover: list[A] = field(default_factory=list[A])

    def poll_up_to(self, n: int) -> list[A]:
        """Up to ``n`` messages for a take, none while takes are parked."""
        if self.unsubscribed:
            rest, self.leftover = self.leftover, []
            return rest
        return [] if self.pollers else self.backing.poll_up_to(n)


class Hub[A]:
    __slots__ = (
        "atomic",
        "ended",
        "is_shutdown",
        "lock",
        "scope",
        "shutdown_waiters",
        "strategy",
        "subscribers",
    )

    def __init__(self, atomic: Atomic[A], strategy: Strategy[A]) -> None:
        self.atomic = atomic
        self.strategy = strategy
        self.subscribers = Subscribers[A]()
        # Runs on other threads share a hub: everything in it, the store
        # included, changes holding this. A parked take or publisher is
        # resumed with it let go (``unlocked``), so a woken fiber of the run
        # on this thread, which runs at once, can take it.
        self.lock = atomic._lock
        self.shutdown_waiters = WaitList(self.lock)
        # Subscriptions are closed with this scope.
        self.scope = CloseableScope()
        self.ended: Option[A] = None
        self.is_shutdown = False

    def accepts(self) -> bool:
        """Whether a publish can still deliver."""
        return not self.is_shutdown and self.ended is None

    def is_shutdown_now(self) -> bool:
        return self.is_shutdown

    def ended_now(self) -> Option[A]:
        return self.ended

    # The methods below are called holding ``lock``.

    def final_for(self, reader: Reader[A]) -> Option[A]:
        """The final message, once ``reader`` has nothing left to read before it. Other takes
        may still be waiting for messages buffered before the end."""
        return self.ended if reader.backing.is_empty() else None

    def publishers_wait(self) -> bool:
        """Whether publishes wait for room, which a new one must not overtake."""
        return isinstance(self.strategy, BackPressureStrategy) and bool(self.strategy.publishers)

    def complete_subscribers(self) -> None:
        self.strategy.complete_subscribers_unsafe(self.atomic, self.subscribers)

    def on_empty_space(self) -> None:
        self.strategy.on_pubsub_empty_space_unsafe(self.atomic, self.subscribers)

    def subscribe(self) -> Reader[A]:
        with self.lock:
            backing = self.atomic.subscribe()
            return Reader(backing, self.atomic.replay_window(), Pollers(backing))

    def unsubscribe(self, reader: Reader[A], by: int) -> None:
        with self.lock:
            self._unsubscribe(reader, by)

    def _unsubscribe(self, reader: Reader[A], by: int) -> None:
        """Interrupt the parked takes (by fiber ``by``), then leave."""
        if reader.unsubscribed:
            return
        reader.unsubscribed = True
        pollers = reader.pollers
        if pollers._reserved:
            reader.leftover = reader.backing.poll_all()
        interrupted = Failure(interrupt_cause(by))
        try:
            run_all(pollers._take_all(), lambda poller: poller.done(interrupted))
        finally:
            self.subscribers.pop(reader.backing, None)
            reader.backing.unsubscribe()
            reader.replay.close()
            self.on_empty_space()

    def end(self, final: A) -> None:
        """Every waiting publish returns ``False``, and every parked take
        gets its message or looks again. A take resumed by a publish still going
        on can end the hub before the others are given theirs, so that is done
        here; those parked afterwards have nothing buffered."""
        self.ended = Some(final)
        run_all(
            (
                lambda: self._release_publishers(_FALSE),
                self.complete_subscribers,
                self._wake_takers,
            ),
            _call,
        )

    def shut_down(self, by: int) -> None:
        """Interrupt (by fiber ``by``) the publishes still waiting, in this
        same step: in a later one, a subscription that closed would have made
        room for them."""
        self.is_shutdown = True
        interrupted = _FailCause(interrupt_cause(by))
        run_all(
            (lambda: self._release_publishers(interrupted), self.shutdown_waiters.notify_all),
            _call,
        )

    def _release_publishers(self, outcome: Effect[bool]) -> None:
        if isinstance(self.strategy, BackPressureStrategy):
            self.strategy._release_publishers(outcome)

    def _wake_takers(self) -> None:
        for subscription in self.subscribers:
            pollers = self.subscribers.get(subscription)
            if pollers is not None:
                run_all(pollers._take_all(), lambda poller: poller._retry())
        self.subscribers.clear()


def _call(f: Callable[[], None]) -> None:
    f()
