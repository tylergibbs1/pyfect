"""A result a step has decided is never lost (CLAUDE.md runtime rules).

Effect's ``Queue.test.ts`` "take interrupted at a yield keeps its message",
generalized: every operation that claims state (takes an item, applies an
update, grabs a permit) runs with every step budget and prefix length, and
is interrupted at each point where it gives the scheduler a turn (a yield
or a step-budget pause). Whatever it claimed must reach its own
continuation, or stay where it was. A primitive breaks this by returning
the claimed value as an effect for a later step (``_Succeed``) instead of
an ``Exit`` or ``run_known(...)``, by claiming in one step and returning in
another, or by handing it on with ``succeed_with``. The loop may pause
before a ``succeed_with`` continuation only every ``_INLINE_STEPS`` of
them, which a sweep rarely lines up with a frame's exit, so each case also
runs with every continuation a possible pause.

Each case with a ``wake`` also runs across threads: the wake runs in a run of
its own on another thread while the target's run is busy, so the wake-up waits
in the target's run, and the target is then interrupted, which reaches it
first. A wake-up decides nothing, so the interrupt wins and nothing is claimed
for the target; a primitive that decides for a parked fiber of another run (an
offer admitted for it, a message published for it) loses what it decided when
the target's timeout came first. The dogfood contention soak on 0.6.2 lost
taken items this way, and reported offers and publishes that went in as timed
out.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

import pyfect as fx
import pyfect._fiber as fiber_module
from pyfect import pubsub, stdio, stream, testing
from pyfect import scope as fx_scope
from pyfect._wake_tracking import WakeTracker
from pyfect.ai import _budget, language_model, prompt, tool_ledger
from pyfect.ai import budget as ai_budget
from pyfect.duration import Duration
from pyfect.encoding import tar
from pyfect.encoding import zip as encoding_zip
from pyfect.pull import catch_done
from pyfect.scheduler import BACKGROUND, Cancel, Scheduler, Task
from pyfect.tracer import CurrentTracer, Ended, NativeSpan, SpanRequest, Tracer

_BUDGETS = (1, 2, 3, 31, 32, 33)
_PREFIXES = range(36)


class _InterruptAt:
    """The run's scheduler, except that the ``at``-th task scheduled for
    the target is preceded by an interrupt of the target, sent from the
    scheduler's thread (so it is delivered at once)."""

    def __init__(self, inner: Scheduler, at: int) -> None:
        self.inner = inner
        self.at = at
        self.seen = 0
        self.target: fx.Fiber[Any, Any] | None = None
        self.fired = False

    def schedule(self, task: Task, priority: int = 0) -> None:
        self.seen += 1
        target = self.target
        if self.seen == self.at and target is not None:
            self.fired = True
            self.inner.schedule(lambda: target.interrupt_as_unsafe(None))
        self.inner.schedule(task)

    def call_later(self, delay: Duration, task: Task, *, daemon: bool = False) -> Cancel:
        return self.inner.call_later(delay, task, daemon=daemon)

    def track(self, tracker: WakeTracker, f: Callable[[], None]) -> None:
        self.inner.track(tracker, f)

    def outside_work(self) -> WakeTracker:
        return self.inner.outside_work()


@dataclass
class _Case:
    """``setup`` makes the state; ``op`` claims from it (the target fiber);
    ``wake`` runs after the target has started (e.g. offers the item a
    parked taker waits for); ``check`` names what was lost, if anything."""

    setup: Callable[[], fx.Effect[Any, Any, Any]]
    op: Callable[[Any, list[Any]], fx.Effect[Any, Any]]
    check: Callable[[Any, list[Any]], fx.Effect[str | None]]
    wake: Callable[[Any], fx.Effect[Any]] = field(default=lambda _: fx.void)


def _once_parked(eff: fx.Effect[Any]) -> fx.Effect[Any]:
    """``eff`` after enough turns for the target to get through its prefix
    (one pause per step at the smallest budget) and park: started by
    ``fork``, it has not run yet when ``wake`` starts."""
    return fx.for_each(range(2 * max(_PREFIXES) + 8), lambda _: fx.yield_now()).and_then(eff)


def _prefixed(k: int, eff: fx.Effect[Any, Any]) -> fx.Effect[Any, Any]:
    @fx.gen
    def body():
        for _ in range(k):
            yield from fx.void
        return (yield from eff)

    return body


def _attempt(case: _Case, budget: int, k: int, at: int) -> tuple[bool, str | None]:
    seen: list[Any] = []

    def under(inner: Scheduler) -> fx.Effect[tuple[bool, str | None]]:
        sched = _InterruptAt(inner, at)

        @fx.gen
        def program():
            state = yield from case.setup()
            target = (
                yield from _prefixed(k, case.op(state, seen))
                .pipe(fx.provide_service(fx.MaxOpsBeforeYield, budget))
                .pipe(fx.provide_service(fx.CurrentScheduler, sched))
                .fork()
            )
            sched.target = target
            yield from case.wake(state)
            yield from target.await_exit()
            for _ in range(4):
                yield from fx.yield_now()
            return sched.fired, (yield from case.check(state, seen))

        return fx.scoped(program)

    return fx.run_blocking(fx.CurrentScheduler().flat_map(under))


def _sweep(
    case: _Case, budgets: Sequence[int] = _BUDGETS, prefixes: Sequence[int] = _PREFIXES
) -> list[tuple[int, int, int, str]]:
    lost: list[tuple[int, int, int, str]] = []
    for budget in budgets:
        for k in prefixes:
            at = 0
            while True:
                at += 1
                fired, problem = _attempt(case, budget, k, at)
                if problem is not None:
                    lost.append((budget, k, at, problem))
                if not fired:
                    break
    return lost


def _queue_case(
    take: Callable[[fx.Queue[int], list[Any]], fx.Effect[Any]], *, parked: bool
) -> _Case:
    def setup() -> fx.Effect[fx.Queue[int]]:
        made = fx.Queue[int].unbounded()
        return made if parked else made.tap(lambda q: q.offer(1))

    def check(q: fx.Queue[int], seen: list[Any]) -> fx.Effect[str | None]:
        return q.clear().map(
            lambda left: None if [*seen, *left] == [1] else f"saw {seen}, left {list(left)}"
        )

    def wake(q: fx.Queue[int]) -> fx.Effect[Any]:
        return _once_parked(q.offer(1)) if parked else fx.void

    return _Case(setup, take, check, wake)


# Each hands what it took straight to its own continuation (Effect's
# guarantee: that continuation gets it; later ones are ordinary steps).
_QUEUE_TAKES: dict[str, Callable[[fx.Queue[int], list[Any]], fx.Effect[Any]]] = {
    "take": lambda q, seen: q.take().map(seen.append),
    "take_all": lambda q, seen: q.take_all().map(seen.extend),
    "take_n": lambda q, seen: q.take_n(1).map(seen.extend),
    "take_between": lambda q, seen: q.take_between(1, 2).map(seen.extend),
}


def _ended_queue_case(take: Callable[[fx.Queue[int], list[Any]], fx.Effect[Any]]) -> _Case:
    """The last take of an ended queue wakes its awaiters, and the first of
    them interrupts the taker (Effect #10737): the claim's own wake-ups
    must not reach the taker before its item does."""
    takers: list[fx.Fiber[Any, Any]] = []

    @fx.gen
    def made():
        q = yield from fx.Queue[int, fx.Done].bounded(1)
        yield from q.offer(1)
        yield from q.end()
        interrupt_taker = fx.suspend(lambda: takers[-1].interrupt() if takers else fx.void)
        yield from q.await_done().ignore().and_then(interrupt_taker).fork(start_immediately=True)
        return q

    def op(q: fx.Queue[int], seen: list[Any]) -> fx.Effect[Any]:
        return fx.with_fiber(lambda fiber: fx.sync(lambda: takers.append(fiber))).and_then(
            take(q, seen)
        )

    def check(q: fx.Queue[int], seen: list[Any]) -> fx.Effect[str | None]:
        return q.clear().map(
            lambda left: None if [*seen, *left] == [1] else f"saw {seen}, left {list(left)}"
        )

    return _Case(lambda: made, op, check)


def _pubsub_case(
    *,
    parked: bool,
    make: Callable[[], fx.Effect[fx.PubSub[int]]] = fx.PubSub[int].unbounded,
    take: Callable[[Any, list[Any]], fx.Effect[Any]] = lambda sub, seen: sub.take().map(
        seen.append
    ),
) -> _Case:
    def setup() -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def made():
            ps = yield from make()
            sub = yield from ps.subscribe()
            if not parked:
                yield from ps.publish(1)
            return ps, sub

        return made

    def op(state: Any, seen: list[Any]) -> fx.Effect[Any]:
        return take(state[1], seen)

    def check(state: Any, seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(left: Sequence[int]) -> str | None:
            return None if [*seen, *left] == [1] else f"saw {seen}, left {list(left)}"

        return state[1].take_up_to(10).map(verdict)

    def wake(state: Any) -> fx.Effect[Any]:
        return _once_parked(state[0].publish(1)) if parked else fx.void

    return _Case(setup, op, check, wake)


class _OneAtATime[A](pubsub.DroppingStrategy[A]):
    """A user strategy: gives a parked take a message only when no other
    take is parked behind it."""

    def complete_pollers_unsafe(
        self,
        pubsub: pubsub.Atomic[A],
        subscribers: pubsub.Subscribers[A],
        subscription: pubsub.BackingSubscription[A],
        pollers: pubsub.Pollers[A],
    ) -> None:
        if len(pollers) == 1 and (polled := subscription.poll()) is not None:
            poller = pollers.take()
            assert poller is not None
            poller.succeed(polled.value)


def _custom_strategy() -> fx.Effect[fx.PubSub[int]]:
    return fx.PubSub.make(pubsub.Atomic[int].unbounded, _OneAtATime[int])


def _ref_case() -> _Case:
    def op(ref: fx.Ref[int], seen: list[Any]) -> fx.Effect[Any]:
        return ref.update(lambda x: x + 1).map(lambda _: seen.append(1))

    def check(ref: fx.Ref[int], seen: list[Any]) -> fx.Effect[str | None]:
        return ref.get().map(lambda v: None if v == len(seen) else f"value {v}, saw {seen}")

    return _Case(lambda: fx.Ref.make(0), op, check)


def _tool_ledger_case() -> _Case:
    """``ToolLedger.begin`` claims a tool call by recording its intent: the claim reaches
    its continuation, or no intent is recorded (a lost claim would report a call that never
    ran as one whose outcome is unknown)."""

    def op(ledger: tool_ledger.ToolLedgerService, seen: list[Any]) -> fx.Effect[Any, Any]:
        return ledger.begin("c1", "Pay").map(seen.append)

    def check(ledger: tool_ledger.ToolLedgerService, seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(entry: object) -> str | None:
            claimed = seen == [tool_ledger.Claimed()] and entry == tool_ledger.Pending("Pay")
            return None if claimed or (seen == [] and entry is None) else f"saw {seen}, {entry}"

        return ledger.lookup("c1").map(verdict).or_die()

    return _Case(lambda: fx.sync(tool_ledger.memory), op, check)


def _budget_case(claim: str) -> _Case:
    """A tool call is spent as it is claimed, so it reaches the claim's continuation; a
    request's reservation is held, and whatever ends it gives it back."""
    limits = ai_budget.Limits(
        requests=1,
        tool_calls=1,
        total_tokens=10,
        max_output_tokens=5,
        estimate_input_tokens=lambda _: 2,
    )
    options = language_model.ProviderOptions(prompt.make("hi"))

    def op(shared: ai_budget.Budget, seen: list[Any]) -> fx.Effect[Any, Any]:
        if claim == "tool call":
            taken = _budget.tool_call().map(lambda _: seen.append(1))
        else:
            request = _budget.metered_request(options, lambda: fx.succeed([]))
            taken = request.map(lambda _: seen.append(1))
        return taken.pipe(ai_budget.provide(shared))

    def check(shared: ai_budget.Budget, seen: list[Any]) -> fx.Effect[str | None]:
        def problem(spent: ai_budget.Spent, held: ai_budget.Spent) -> str | None:
            counted = spent.tool_calls if claim == "tool call" else spent.requests
            kept = counted == len(seen) if claim == "tool call" else counted >= len(seen)
            return (
                None if kept and held == ai_budget.Spent() else f"{spent}, held {held}, saw {seen}"
            )

        return shared.spent().zip(shared.held()).map(lambda both: problem(*both))

    return _Case(lambda: ai_budget.make(limits), op, check)


def _synchronized_ref_case() -> _Case:
    """The update runs under the lock, inside ``with_permits``' interruptible
    region; as in Effect, an interrupt landing after it but before the
    region ends fails the caller with the update applied. What must hold:
    it is applied at most once, a caller that saw it applied it, and the
    lock is free again."""

    def op(ref: fx.SynchronizedRef[int], seen: list[Any]) -> fx.Effect[Any]:
        return ref.update(lambda x: x + 1).map(lambda _: seen.append(1))

    def check(ref: fx.SynchronizedRef[int], seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(v: int) -> str | None:
            return None if v in (0, 1) and v >= len(seen) else f"value {v}, saw {seen}"

        free = ref.update(lambda x: x).timeout("1 second").exit()
        return (
            ref.get()
            .map(verdict)
            .zip(free)
            .map(lambda t: t[0] or (None if isinstance(t[1], fx.Success) else "lock still held"))
        )

    return _Case(lambda: fx.SynchronizedRef.make(0), op, check)


def _callback_case() -> _Case:
    """A callback whose ``register`` claims and resumes before returning, as
    an offer to a full queue that frees up while it parks: the claimed result
    must be the step's outcome, not an effect for a later step. Found by the
    interleaving harness (tests/interleave)."""

    def op(items: list[int], seen: list[Any]) -> fx.Effect[Any]:
        def register(resume: Callable[[fx.Effect[int]], None]) -> None:
            resume(fx.succeed(items.pop()))

        return fx.callback(register).map(seen.append)

    def check(items: list[int], seen: list[Any]) -> fx.Effect[str | None]:
        return fx.sync(lambda: None if [*seen, *items] == [1] else f"saw {seen}, left {items}")

    return _Case(lambda: fx.sync(lambda: [1]), op, check)


def _semaphore_case(*, parked: bool) -> _Case:
    def setup() -> fx.Effect[fx.Semaphore]:
        made = fx.Semaphore.make(1)
        return made.tap(lambda s: s.take(1)) if parked else made

    def op(sem: fx.Semaphore, seen: list[Any]) -> fx.Effect[Any]:
        return sem.take(1).map(seen.append)

    def check(sem: fx.Semaphore, seen: list[Any]) -> fx.Effect[str | None]:
        return sem.available.map(
            lambda free: None if free + len(seen) == 1 else f"free {free}, saw {seen}"
        )

    def wake(sem: fx.Semaphore) -> fx.Effect[Any]:
        return _once_parked(sem.release(1)) if parked else fx.void

    return _Case(setup, op, check, wake)


def _semaphore_traced_case(*, parked: bool) -> _Case:
    """``with_permits_traced``: the permits come back however the op ends, the
    body ran at most once, and the wait's span, if one was made, has ended."""

    def setup() -> fx.Effect[tuple[fx.Semaphore, list[NativeSpan]]]:
        made = fx.Semaphore.make(1)
        sem = made.tap(lambda s: s.take(1)) if parked else made
        return sem.map(lambda s: (s, list[NativeSpan]()))

    def op(state: tuple[fx.Semaphore, list[NativeSpan]], seen: list[Any]) -> fx.Effect[Any]:
        sem, spans = state

        def span(request: SpanRequest) -> NativeSpan:
            made = NativeSpan(request)
            spans.append(made)
            return made

        traced = sem.with_permits_traced(_ran(seen), "wait")
        return traced.pipe(fx.provide_service(CurrentTracer, Tracer.make(span)))

    def check(
        state: tuple[fx.Semaphore, list[NativeSpan]], seen: list[Any]
    ) -> fx.Effect[str | None]:
        sem, spans = state
        open_spans = [span for span in spans if not isinstance(span.status, Ended)]

        def verdict(free: int) -> str | None:
            kept = free == 1 and len(seen) <= 1 and not open_spans
            return None if kept else f"free {free}, saw {seen}, open spans {open_spans}"

        return sem.available.map(verdict)

    def wake(state: tuple[fx.Semaphore, list[NativeSpan]]) -> fx.Effect[Any]:
        return _once_parked(state[0].release(1)) if parked else fx.void

    return _Case(setup, op, check, wake)


def _semaphore_take_scoped_case(*, parked: bool) -> _Case:
    """Permits taken are held by the scope's finalizer; an interrupted take holds none."""

    def setup() -> fx.Effect[tuple[fx.Semaphore, fx.scope.CloseableScope]]:
        made = fx.Semaphore.make(1)
        sem = made.tap(lambda s: s.take(1)) if parked else made
        return sem.zip(fx.scope.make())

    def op(state: tuple[fx.Semaphore, fx.scope.CloseableScope], seen: list[Any]) -> fx.Effect[Any]:
        sem, scope = state
        return sem.take_scoped(1).pipe(fx.scope.provide(scope)).map(seen.append)

    def check(
        state: tuple[fx.Semaphore, fx.scope.CloseableScope], seen: list[Any]
    ) -> fx.Effect[str | None]:
        sem, scope = state
        held = scope.finalizer_count
        return sem.available.map(
            lambda free: (
                None
                if free + held == 1 and len(seen) <= held
                else f"free {free}, held {held}, saw {seen}"
            )
        )

    def wake(state: tuple[fx.Semaphore, fx.scope.CloseableScope]) -> fx.Effect[Any]:
        return _once_parked(state[0].release(1)) if parked else fx.void

    return _Case(setup, op, check, wake)


def _partitioned_semaphore_case(*, parked: bool) -> _Case:
    def setup() -> fx.Effect[fx.PartitionedSemaphore[str]]:
        made = fx.PartitionedSemaphore[str].make(1)
        return made.tap(lambda s: s.take("a")) if parked else made

    def op(sem: fx.PartitionedSemaphore[str], seen: list[Any]) -> fx.Effect[Any]:
        return sem.take("b").map(seen.append)

    def check(sem: fx.PartitionedSemaphore[str], seen: list[Any]) -> fx.Effect[str | None]:
        return sem.available.map(
            lambda free: None if free + len(seen) == 1 else f"free {free}, saw {seen}"
        )

    def wake(sem: fx.PartitionedSemaphore[str]) -> fx.Effect[Any]:
        return _once_parked(sem.release(1)) if parked else fx.void

    return _Case(setup, op, check, wake)


def _archive_body_case(decode: Callable[[], Any], encoded: bytes, body: bytes) -> _Case:
    """A pull of an entry's body takes bytes from the decoder's input."""

    def setup() -> fx.Effect[Any, Any, Any]:
        source: Any = stream.make(encoded).pipe_through_channel(decode())

        def opened(scope: Any) -> Any:
            def entries(pull: Any) -> Any:
                return pull

            def body(chunk: Any) -> Any:
                return chunk[0].body.channel.to_pull_scoped(scope)

            return source.channel.to_pull_scoped(scope).flat_map(entries).flat_map(body)

        return fx_scope.make().flat_map(opened)

    def op(pull: Any, seen: list[Any]) -> fx.Effect[Any, Any]:
        return pull.map(seen.extend)

    def check(pull: Any, seen: list[Any]) -> fx.Effect[str | None]:
        @fx.gen
        def read_rest():
            rest = list(seen)
            while True:
                chunks = yield from catch_done(pull, lambda _: fx.succeed(None))
                if chunks is None:
                    break
                rest.extend(chunks)
            return None if b"".join(rest) == body else f"read {b''.join(rest)!r}"

        return read_rest

    return _Case(setup, op, check)


_ARCHIVE_BODY = b"the body of the entry" * 40


def _encoded(encode: Callable[[], Any], entry: Any) -> bytes:
    made: Any = stream.make(entry).pipe_through_channel(encode()).run_bytes()
    return fx.run_blocking(made)


def _offer_case(
    offer: Callable[[fx.Queue[int], list[Any]], fx.Effect[Any]],
) -> _Case:
    """An offer to a full queue, woken by a take. What must hold: the item
    went in exactly when the caller saw it go in."""

    def setup() -> fx.Effect[fx.Queue[int]]:
        return fx.Queue[int].bounded(1).tap(lambda q: q.offer(0))

    def check(q: fx.Queue[int], seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(left: list[int]) -> str | None:
            went_in = [x for x in left if x == 1]
            return None if went_in == seen else f"saw {seen}, left {left}"

        return q.clear().map(verdict)

    def wake(q: fx.Queue[int]) -> fx.Effect[Any]:
        return _once_parked(q.take())

    return _Case(setup, offer, check, wake)


def _publish_case() -> _Case:
    """A publish to a full back-pressure hub, woken by a take: the message
    reached the subscriber exactly when the caller saw it published."""

    def setup() -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def made():
            ps = yield from fx.PubSub[int].bounded(1)
            sub = yield from ps.subscribe()
            yield from ps.publish(0)
            return ps, sub

        return made

    def op(state: tuple[fx.PubSub[int], Any], seen: list[Any]) -> fx.Effect[Any]:
        return state[0].publish(1).map(lambda ok: ok and seen.append(1))

    def check(state: Any, seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(left: Sequence[int]) -> str | None:
            went_in = [x for x in left if x == 1]
            return None if went_in == seen else f"saw {seen}, left {list(left)}"

        return state[1].take_up_to(10).map(verdict)

    def wake(state: Any) -> fx.Effect[Any]:
        return _once_parked(state[1].take())

    return _Case(setup, op, check, wake)


def _tx_queue_case() -> _Case:
    def check(q: fx.TxQueue[int], seen: list[Any]) -> fx.Effect[str | None]:
        return q.clear().map(
            lambda left: None if [*seen, *left] == [1] else f"saw {seen}, left {list(left)}"
        )

    return _Case(
        fx.TxQueue[int].unbounded,
        lambda q, seen: q.take().map(seen.append),
        check,
        lambda q: _once_parked(q.offer(1)),
    )


def _pool_case() -> _Case:
    """A borrower waiting for the only item, woken by its return: the item is
    never stranded, however the borrower ends."""

    def setup() -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def made():
            pool = yield from fx.Pool.make(fx.succeed(7), size=1)
            holder = yield from fx_scope.make()
            yield from pool.get().pipe(fx_scope.provide(holder))
            return pool, holder

        return made

    def op(state: Any, seen: list[Any]) -> fx.Effect[Any]:
        return fx.scoped(state[0].get().map(seen.append))

    def check(state: Any, seen: list[Any]) -> fx.Effect[str | None]:
        again = fx.scoped(state[0].get()).timeout_option("2 seconds")
        return again.map(lambda got: None if got is not None else f"item stranded, saw {seen}")

    def wake(state: Any) -> fx.Effect[Any]:
        return _once_parked(state[1].close(fx.Success(None)))

    return _Case(setup, op, check, wake)


def _pool_reserve_case() -> _Case:
    """Reserving the full item grows the pool for the borrower queued behind it. However the
    reservation ends, the item's capacity is counted as before and that borrower is served."""

    def setup() -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def made():
            second = yield from fx.Deferred[int].make()
            items = [second.wait(), fx.succeed(1)]
            pool = yield from fx.Pool.make_with_ttl(
                fx.suspend(items.pop), min=0, max=2, concurrency=2, time_to_live="1 minute"
            )
            yield from pool.get()
            yield from pool.get()
            queued = yield from fx.scoped(pool.get()).fork(start_immediately=True)
            for _ in range(4):  # let the pool start on the item that borrower needs
                yield from fx.yield_now()
            return pool, second, queued

        return made

    def op(state: Any, seen: list[Any]) -> fx.Effect[Any]:
        return fx.scoped(state[0].reserve(1)).map(seen.append)

    def check(
        state: tuple[fx.Pool[int], fx.Deferred[int], fx.Fiber[int]], seen: list[Any]
    ) -> fx.Effect[str | None]:
        pool, second, queued = state

        @fx.gen
        def verdict():
            usage, reservations = pool.state.usage, [i.reservations for i in pool.state.items]
            yield from second.succeed(2)
            served = yield from queued.join().timeout_option("2 seconds")
            if served is None:
                return f"borrower stranded, saw {seen}"
            kept = usage == 3 and reservations == [0]
            return None if kept else f"usage {usage}, reservations {reservations}, saw {seen}"

        return verdict

    return _Case(setup, op, check)


class _OneChunk:
    """Standard input of one chunk, then its end."""

    def __init__(self) -> None:
        self.chunks = [b"1"]

    def readline(self) -> str:
        return self.chunks.pop().decode() if self.chunks else ""


def _stdin_case() -> _Case:
    """A finished read that nobody claimed: a pull claims its chunk, or leaves it for the
    next."""

    def setup() -> fx.Effect[Any]:
        source: Any = _OneChunk()
        wait = stdio._wait_for_read(source)  # pyright: ignore[reportPrivateUsage]
        return wait.map(lambda _: source)

    def op(source: Any, seen: list[Any]) -> fx.Effect[Any, Any]:
        pull = stdio._pull(source)  # pyright: ignore[reportPrivateUsage]
        return pull.map(seen.extend)

    def check(source: Any, seen: list[Any]) -> fx.Effect[str | None]:
        def verdict(exit_: fx.Exit[tuple[bytes, ...], Any]) -> str | None:
            left = exit_.value if isinstance(exit_, fx.Success) else ()
            return None if [*seen, *left] == [b"1"] else f"saw {seen}, left {left}"

        pull = stdio._pull(source)  # pyright: ignore[reportPrivateUsage]
        return pull.exit().map(verdict)

    return _Case(setup, op, check)


# Not transactions (``TxQueue.take``): as in Effect's ``tx``, the commit runs
# in an uninterruptible region, and an interrupt that arrives meanwhile fails
# the caller when the region ends, with the commit applied.
_CASES: dict[str, _Case] = {
    **{f"queue.{n} (item there)": _queue_case(t, parked=False) for n, t in _QUEUE_TAKES.items()},
    **{f"queue.{n} (parked)": _queue_case(t, parked=True) for n, t in _QUEUE_TAKES.items()},
    **{f"queue.{n} (ended, awaited)": _ended_queue_case(t) for n, t in _QUEUE_TAKES.items()},
    "queue.poll": _queue_case(
        lambda q, seen: q.poll().map(lambda o: o is not None and seen.append(o.value)),
        parked=False,
    ),
    "queue.clear": _queue_case(lambda q, seen: q.clear().map(seen.extend), parked=False),
    "pubsub.take (item there)": _pubsub_case(parked=False),
    "pubsub.take (parked)": _pubsub_case(parked=True),
    "pubsub.take_all (parked)": _pubsub_case(
        parked=True, take=lambda sub, seen: sub.take_all().map(seen.extend)
    ),
    "pubsub.take_up_to (item there)": _pubsub_case(
        parked=False, take=lambda sub, seen: sub.take_up_to(2).map(seen.extend)
    ),
    "pubsub.take_between (item there)": _pubsub_case(
        parked=False, take=lambda sub, seen: sub.take_between(1, 2).map(seen.extend)
    ),
    "pubsub.take_between (parked)": _pubsub_case(
        parked=True, take=lambda sub, seen: sub.take_between(1, 2).map(seen.extend)
    ),
    "pubsub.take (parked, back pressure)": _pubsub_case(
        parked=True, make=lambda: fx.PubSub[int].bounded(1)
    ),
    "pubsub.take (parked, sliding)": _pubsub_case(
        parked=True, make=lambda: fx.PubSub[int].sliding(1)
    ),
    "pubsub.take (parked, user strategy)": _pubsub_case(parked=True, make=_custom_strategy),
    "callback resumed while registering": _callback_case(),
    "ref.update": _ref_case(),
    "synchronized_ref.update": _synchronized_ref_case(),
    "tool_ledger.begin (memory)": _tool_ledger_case(),
    "ai budget tool call": _budget_case("tool call"),
    "stdio.stdin (read there)": _stdin_case(),
    "ai budget request reservation": _budget_case("request"),
    "pool.reserve (borrower queued)": _pool_reserve_case(),
    "semaphore.take (free)": _semaphore_case(parked=False),
    "semaphore.take (woken)": _semaphore_case(parked=True),
    "semaphore.with_permits_traced (free)": _semaphore_traced_case(parked=False),
    "semaphore.with_permits_traced (woken)": _semaphore_traced_case(parked=True),
    "semaphore.take_scoped (free)": _semaphore_take_scoped_case(parked=False),
    "semaphore.take_scoped (woken)": _semaphore_take_scoped_case(parked=True),
    "partitioned_semaphore.take (free)": _partitioned_semaphore_case(parked=False),
    "partitioned_semaphore.take (woken)": _partitioned_semaphore_case(parked=True),
    "queue.offer (full)": _offer_case(
        lambda q, seen: q.offer(1).map(lambda ok: ok and seen.append(1))
    ),
    "queue.offer_all (full)": _offer_case(
        lambda q, seen: q.offer_all([1]).map(lambda rest: rest or seen.append(1))
    ),
    "pubsub.publish (full, back pressure)": _publish_case(),
    "tar body pull": _archive_body_case(
        tar.decode, _encoded(tar.encode, tar.file("a", _ARCHIVE_BODY)), _ARCHIVE_BODY
    ),
    "zip stored body pull": _archive_body_case(
        encoding_zip.decode,
        _encoded(encoding_zip.encode, encoding_zip.file("a", _ARCHIVE_BODY, method="Store")),
        _ARCHIVE_BODY,
    ),
    "zip deflated body pull": _archive_body_case(
        encoding_zip.decode,
        _encoded(encoding_zip.encode, encoding_zip.file("a", _ARCHIVE_BODY)),
        _ARCHIVE_BODY,
    ),
}


@pytest.mark.parametrize("name", list(_CASES))
def test_a_claimed_result_survives_an_interrupt_at_every_yield(name: str):
    assert _sweep(_CASES[name])[:3] == []


@pytest.mark.parametrize("name", list(_CASES))
def test_a_claimed_result_survives_an_interrupt_before_any_continuation(
    name: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(fiber_module, "_INLINE_STEPS", 1)
    assert _sweep(_CASES[name], budgets=(1, 2), prefixes=range(4))[:3] == []


def _alone(item: int) -> list[int]:
    return [item]


_TAKES: dict[str, Callable[[Any], fx.Effect[Sequence[int], Any]]] = {
    "take": lambda source: source.take().map(_alone),
    "take_all": lambda source: source.take_all(),
    "take_between": lambda source: source.take_between(1, 2),
}


@pytest.mark.parametrize("parked", [False, True], ids=["item there", "parked"])
@pytest.mark.parametrize("take", list(_TAKES))
@pytest.mark.parametrize("source", ["queue", "pubsub"])
@testing.effect
def test_a_take_delivers_before_an_interrupt_from_the_fiber_it_made_room_for(
    source: str, take: str, parked: bool
):
    queue = yield from fx.Queue[int].bounded(1)
    hub = yield from fx.PubSub[int].bounded(1)
    subscription = yield from hub.subscribe()
    offer = queue.offer if source == "queue" else hub.publish
    takes = queue if source == "queue" else subscription
    gate = yield from fx.Latch.make(open=parked)
    seen: list[int] = []

    def taker():
        yield from gate.wait()
        seen.extend((yield from _TAKES[take](takes)))
        yield from fx.yield_now()
        seen.append(-1)

    fiber = yield from fx.gen(taker).fork(start_immediately=True)
    yield from offer(1)
    yield from offer(2).and_then(fiber.interrupt()).fork(start_immediately=True)
    yield from gate.open()
    assert isinstance((yield from fiber.await_exit()), fx.Failure)
    left = [*(yield from queue.clear()), *(yield from subscription.take_up_to(5))]
    assert [*seen, *left] == [1, 2]


def _from_another_thread(eff: fx.Effect[Any]) -> fx.Effect[None]:
    """Run ``eff`` in a run of its own on another thread, keeping this run's
    thread busy meanwhile, so what it wakes here waits in this run."""

    def go() -> None:
        thread = threading.Thread(target=lambda: fx.run_blocking(eff), daemon=True)
        thread.start()
        thread.join(10)
        assert not thread.is_alive(), "the wake did not finish"

    return fx.sync(go)


def _woken_from_another_thread(case: _Case) -> str | None:
    seen: list[Any] = []

    @fx.gen
    def program():
        state = yield from case.setup()
        target = yield from case.op(state, seen).fork()
        for _ in range(8):  # let it park
            yield from fx.yield_now()
        if target.poll_unsafe() is not None:
            return "the target did not park"
        yield from _from_another_thread(case.wake(state))
        yield from fx.sync(lambda: target.interrupt_as_unsafe(None))
        ex = yield from target.await_exit()
        for _ in range(4):
            yield from fx.yield_now()
        lost = yield from case.check(state, seen)
        # Under a timeout the caller sees only that the interrupt won, so
        # the target must not have claimed anything, or run anything, first.
        won = isinstance(ex, fx.Failure) and ex.cause.has_interrupts_only
        if not won:
            return f"the wake-up won: {ex}"
        return lost or (f"ran {seen} although interrupted" if seen else None)

    return fx.run_blocking(fx.scoped(program))


class _Held:
    """``hold(gate)`` runs in a run of its own on another thread, holding a
    permit, a lock or an acquisition until ``release`` (the wake) opens
    ``gate``."""

    def __init__(self, hold: Callable[[fx.Effect[None]], fx.Effect[Any, Any, Any]]) -> None:
        entered = threading.Event()
        self._go = threading.Event()

        def wait() -> None:
            entered.set()
            assert self._go.wait(10)

        self._thread = threading.Thread(
            target=lambda: fx.run_blocking(fx.scoped(hold(fx.sync(wait)))), daemon=True
        )
        self._thread.start()
        assert entered.wait(10)

    def release(self) -> fx.Effect[None]:
        def go() -> None:
            self._go.set()
            self._thread.join(10)
            assert not self._thread.is_alive()

        return fx.sync(go)


def _held_case(
    make: Callable[[], Any],
    hold: Callable[[Any, fx.Effect[None]], fx.Effect[Any, Any, Any]],
    op: Callable[[Any, list[Any]], fx.Effect[Any, Any, Any]],
    check: Callable[[Any, list[Any]], fx.Effect[str | None]],
) -> _Case:
    """``op`` waits for what a run on another thread holds; the wake lets go of it."""

    def setup() -> fx.Effect[tuple[Any, _Held]]:
        def made() -> tuple[Any, _Held]:
            shared = make()
            return shared, _Held(lambda gate: hold(shared, gate))

        return fx.sync(made)

    return _Case(
        setup,
        lambda state, seen: op(state[0], seen),
        lambda state, seen: check(state[0], seen),
        lambda state: state[1].release(),
    )


def _all_permits_back(
    sem: fx.Semaphore | fx.PartitionedSemaphore[str], _seen: list[Any]
) -> fx.Effect[str | None]:
    return sem.available.map(lambda free: None if free == 1 else f"free {free}")


def _permits_or_holder(sem: fx.PartitionedSemaphore[str], seen: list[Any]) -> fx.Effect[str | None]:
    return sem.available.map(
        lambda free: None if free + len(seen) == 1 else f"free {free}, saw {seen}"
    )


def _ran(seen: list[Any]) -> fx.Effect[None]:
    return fx.sync(lambda: seen.append(1))


def _subscription_ref_case(update: Callable[[fx.SubscriptionRef[int]], fx.Effect[Any]]) -> _Case:
    def check(ref: fx.SubscriptionRef[int], seen: list[Any]) -> fx.Effect[str | None]:
        return ref.get().map(lambda v: None if (v != 0) == bool(seen) else f"value {v}, saw {seen}")

    def hold(ref: fx.SubscriptionRef[int], gate: fx.Effect[None]) -> fx.Effect[None]:
        return ref.update_effect(gate.as_)

    return _held_case(
        lambda: fx.SubscriptionRef(0),
        hold,
        lambda ref, seen: update(ref).map(lambda _: seen.append(1)),
        check,
    )


def _rc_ref_case() -> _Case:
    """Waiting for an acquisition another thread's run started: a get the
    interrupt won holds no reference."""

    def setup() -> fx.Effect[Any, Any, Any]:
        started = threading.Event()
        go = threading.Event()

        def acquire() -> int:
            started.set()
            assert go.wait(10)
            return 1

        @fx.gen
        def made():
            ref = yield from fx.RcRef.make(fx.sync(acquire))
            caller = yield from fx_scope.make()
            holder = threading.Thread(target=lambda: fx.run_blocking(fx.scoped(ref.get())))
            holder.start()
            assert started.wait(10)
            return ref, caller, go, holder

        return made

    def op(state: Any, seen: list[Any]) -> fx.Effect[Any]:
        return state[0].get().pipe(fx_scope.provide(state[1])).map(seen.append)

    def wake(state: Any) -> fx.Effect[None]:
        def go() -> None:
            state[2].set()
            state[3].join(10)

        return fx.sync(go)

    def check(state: Any, seen: list[Any]) -> fx.Effect[str | None]:
        held = "acquired" in repr(state[0])
        return fx.succeed(None if held == bool(seen) else f"{state[0]!r}, saw {seen}")

    return _Case(setup, op, check, wake)


def _pool_use_case() -> _Case:
    case = _pool_case()

    def op(state: tuple[fx.Pool[int], Any], seen: list[Any]) -> fx.Effect[Any]:
        return state[0].use(lambda item: fx.sync(lambda: seen.append(item)))

    return _Case(
        case.setup,
        op,
        case.check,
        case.wake,
    )


_CROSS_THREAD_CASES: dict[str, _Case] = {
    **{n: c for n, c in _CASES.items() if "parked" in n or "woken" in n or "full" in n},
    "tx_queue.take (parked)": _tx_queue_case(),
    "pool.get (parked)": _pool_case(),
    "pool.use (parked)": _pool_use_case(),
    "semaphore.with_permits (held)": _held_case(
        lambda: fx.Semaphore(1),
        lambda sem, gate: sem.with_permits(gate),
        lambda sem, seen: sem.with_permits(_ran(seen)),
        _all_permits_back,
    ),
    "partitioned_semaphore.take (held)": _held_case(
        lambda: fx.PartitionedSemaphore[str](1),
        lambda sem, gate: sem.with_permits("a", gate),
        lambda sem, seen: sem.take("b").map(seen.append),
        _permits_or_holder,
    ),
    "partitioned_semaphore.with_permits (held)": _held_case(
        lambda: fx.PartitionedSemaphore[str](1),
        lambda sem, gate: sem.with_permits("a", gate),
        lambda sem, seen: sem.with_permits("b", _ran(seen)),
        _all_permits_back,
    ),
    "subscription_ref.update (held)": _subscription_ref_case(
        lambda ref: ref.update(lambda v: v + 1)
    ),
    "subscription_ref.set (held)": _subscription_ref_case(lambda ref: ref.set(5)),
    "rc_ref.get (acquiring elsewhere)": _rc_ref_case(),
    "deferred.wait": _Case(
        lambda: fx.sync(fx.Deferred[int]),
        lambda d, seen: d.wait().map(seen.append),
        lambda _d, _seen: fx.succeed(None),
        lambda d: d.succeed(1),
    ),
    "latch.when_open": _Case(
        lambda: fx.sync(fx.Latch),
        lambda latch, seen: latch.when_open(_ran(seen)),
        lambda _latch, _seen: fx.succeed(None),
        lambda latch: latch.open(),
    ),
}


@pytest.mark.parametrize("name", list(_CROSS_THREAD_CASES))
def test_a_wake_from_another_threads_run_claims_nothing_after_an_interrupt(name: str):
    assert _woken_from_another_thread(_CROSS_THREAD_CASES[name]) is None


def _woken_in_a_returned_run(case: _Case) -> str | None:
    """``_woken_from_another_thread`` with the target in a run whose caller has
    returned, so its scheduler is adopted and the background thread runs it. A
    task there keeps that thread busy while another thread's run wakes the
    target, then interrupts it from the background thread, its own."""
    seen: list[Any] = []

    @fx.gen
    def start():
        state = yield from case.setup()
        target = yield from case.op(state, seen).fork_daemon()
        for _ in range(8):  # let it park
            yield from fx.yield_now()
        return state, target

    # The case's scoped state outlives the run that made it.
    scope = fx.scope.CloseableScope()
    try:
        return _wake_returned(
            case, seen, fx.run_blocking(start.pipe(fx.provide_service(fx.Scope, scope)))
        )
    finally:
        fx.run_blocking(scope.close(fx.Success(None)))


def _wake_returned(
    case: _Case, seen: list[Any], started: tuple[Any, fx.Fiber[Any, Any]]
) -> str | None:
    state, target = started
    if target.poll_unsafe() is not None:
        return "the target did not park"
    busy, go = threading.Event(), threading.Event()

    def hold_then_interrupt() -> None:
        busy.set()
        assert go.wait(10)
        target.interrupt_as_unsafe(None)

    BACKGROUND.schedule(hold_then_interrupt)
    if not busy.wait(10):
        return "the background thread did not run the adopted run's tasks"
    fx.run_blocking(fx.scoped(case.wake(state)))
    go.set()
    ex = fx.run_blocking(target.await_exit())
    settle = fx.yield_now()
    for _ in range(3):
        settle = settle.and_then(fx.yield_now())
    lost = fx.run_blocking(settle.and_then(case.check(state, seen)))
    won = isinstance(ex, fx.Failure) and ex.cause.has_interrupts_only
    if not won:
        return f"the wake-up won: {ex}"
    return lost or (f"ran {seen} although interrupted" if seen else None)


@pytest.mark.parametrize("name", list(_CROSS_THREAD_CASES))
def test_a_wake_of_a_returned_runs_fiber_claims_nothing_after_an_interrupt(name: str):
    assert _woken_in_a_returned_run(_CROSS_THREAD_CASES[name]) is None
