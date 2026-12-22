"""Effect's ``forEach``, op for op, so fibers interleave as they do there.

One at a time it is a ``whileLoop`` over the items (``forEachSequential``).
Concurrently it is ``iterateConcurrentImpl``, as fixed after 4.2.1
(Effect-TS/effect#12054): items whose effect is already an exit are taken as
they are; the first that is not parks the caller, which then forks one child
per item (started at once, as interruptible as the caller), at most ``limit``
alive. The first failure starts nothing more and interrupts the rest, later
failures add their causes, and the caller goes on once every child has ended.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import partial
from typing import Any, Never, cast

from pyfect._cause_election import late_sibling_cause
from pyfect._core import Effect, _Callback, _FlatMap, _FromExit, _Succeed, _Suspend
from pyfect._fiber import Fiber, current_fiber
from pyfect._primitives import _While, known_exit
from pyfect.cause import Cause, Interrupt
from pyfect.cause import die as die_cause
from pyfect.exit import Exit, Failure, Success

_VOID: Effect[None] = _Succeed(None)
_END = object()


def for_each_into[T, B, X, E, R](
    items: Iterable[T],
    f: Callable[[T], Effect[B, E, R]],
    limit: int,
    collect: Callable[[list[B]], X] | None,
) -> Effect[X, E, R]:
    """Run ``f`` on every item, up to ``limit`` at once, ending with
    ``collect(results)``, or with ``None`` and no results kept if
    ``collect`` is ``None`` (Effect's ``discard``). ``items`` is read each
    time the effect runs."""

    def start() -> Effect[Any, E, R]:
        if limit == 1:
            return _sequential(items, f, collect)
        todo = list(items)
        out: list[Any] | None = None if collect is None else [None] * len(todo)
        eff = _concurrent(todo, f, limit, out)
        if collect is None:
            return _VOID if eff is None else _FlatMap(eff, _to_void)
        collect_ = collect

        def result(_: object = None) -> Effect[X]:
            return _Succeed(collect_(cast("list[B]", out)))

        return result() if eff is None else _FlatMap(eff, result)

    return _Suspend(start)


def _to_void(_: object) -> Effect[None]:
    return _VOID


def _sequential[T, B, X, E, R](
    items: Iterable[T],
    f: Callable[[T], Effect[B, E, R]],
    collect: Callable[[list[B]], X] | None,
) -> Effect[Any, E, R]:
    out: list[B] = []
    it = iter(items)
    current: list[Any] = [next(it, _END)]
    if current[0] is _END:
        return _VOID if collect is None else _Succeed(collect([]))

    def more() -> bool:
        return current[0] is not _END

    def body() -> Effect[B, E, R]:
        return f(current[0])

    def step(b: B) -> None:
        if collect is not None:
            out.append(b)
        current[0] = next(it, _END)

    loop = _While(more, body, step)
    if collect is None:
        return loop
    return _FlatMap(loop, lambda _: _Succeed(collect(out)))


def _concurrent[T, B, E, R](
    items: list[T], f: Callable[[T], Effect[B, E, R]], limit: int, out: list[Any] | None
) -> Effect[None, E, R] | None:
    """Take the items whose effect is already an exit, forking nothing. ``None`` if that
    is all of them, else the effect to continue with: the first failure, or the wait for
    the children of the items from the first other one on."""
    for i, item in enumerate(items):
        eff = f(item)
        known = known_exit(eff)
        if known is None:
            break
        if isinstance(known, Failure):
            return _FromExit(known)
        if out is not None:
            out[i] = known.value
    else:
        return None
    fibers: dict[Fiber[Any, Any], None] = {}

    def register(resume: Callable[[Effect[None, E, R]], None]) -> Effect[None, Never, R]:
        parent = cast("Fiber[Any, Any]", current_fiber())
        workers = _Workers(
            parent, resume, items, f, limit=limit, out=out, fibers=fibers, index=i, first=eff
        )
        return workers.start()

    # A supervisor is told the caller blocks on the children alive.
    return _Callback(register, fibers.keys())


class _Workers[T, B, E, R]:
    """The parked caller's children (Effect's ``runConcurrent``).

    A child can end while ``_pump`` forks another one or calls ``f``. Its observer then
    only records the exit: refilling, interrupting the rest and resuming the caller are
    left to the pump that is running, which sees every child it started."""

    __slots__ = (
        "f",
        "fibers",
        "first",
        "index",
        "interrupting",
        "items",
        "limit",
        "out",
        "parent",
        "pumping",
        "resume",
        "terminal",
    )

    def __init__(
        self,
        parent: Fiber[Any, Any],
        resume: Callable[[Effect[None, E, R]], None],
        items: list[T],
        f: Callable[[T], Effect[B, E, R]],
        *,
        limit: int,
        out: list[Any] | None,
        fibers: dict[Fiber[Any, Any], None],
        index: int,
        first: Effect[B, E, R],
    ) -> None:
        self.parent = parent
        self.resume = resume
        self.items = items
        self.f = f
        self.limit = limit
        self.out = out
        self.fibers = fibers  # the children alive
        self.index = index
        # The effect of item ``index``, made before the caller parked.
        self.first: Effect[B, E, R] | None = first
        # How the call ends, once that is decided: a failure, or a success if the caller
        # was interrupted before one.
        self.terminal: Exit[None, E] | None = None
        self.pumping: bool = False
        self.interrupting: bool = False

    def start(self) -> Effect[None, Never, R]:
        """Start the first children; the canceler."""
        self._pump()
        # It fails with the first failure, if there was one, as Effect's does.
        return cast("Effect[None, Never, R]", _Callback(self._cancel, self.fibers.keys()))

    def _cancel(self, resume: Callable[[Effect[None, E, R]], None]) -> None:
        """The caller was interrupted, maybe by a child being forked: the pump running
        then takes that child in before it interrupts and awaits them all."""
        if self.terminal is None:
            self.terminal = Success(None)
        self.resume = resume
        self._pump()

    def _pump(self) -> None:
        if self.pumping:
            return
        self.pumping = True
        try:
            self._fork_items()
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            self._fail(die_cause(exc))
        finally:
            self.pumping = False
        if not self.fibers:
            self.resume(_VOID if self.terminal is None else _FromExit(self.terminal))
        elif self.terminal is not None and not self.interrupting:
            self.interrupting = True  # pragma: no mutate, a second interrupt only costs time
            annotations = self.parent._interruptor_annotations()
            for child in list(self.fibers):
                child.interrupt_as_unsafe(self.parent.id, annotations)

    def _fork_items(self) -> None:
        """Take items until the call's end is decided, the limit is reached or none are left."""
        items, fibers = self.items, self.fibers
        while self.index < len(items) and len(fibers) < self.limit and self.terminal is None:
            i = self.index
            self.index += 1
            eff = self.first if self.first is not None else self.f(items[i])
            self.first = None
            known = known_exit(eff)
            if known is not None:
                self._record(i, known)
                continue
            if self.terminal is not None:
                return  # ``f`` ended a sibling, which failed, before it returned ``eff``
            # Daemons, as in Effect; the caller waits for every child anyway.
            fiber = self.parent._fork(
                eff,
                daemon=True,  # pragma: no mutate
                start_immediately=True,
                uninterruptible="inherit",
            )
            if fiber._exit is not None:
                self._record(i, fiber._exit)
                continue
            fibers[fiber] = None
            fiber.add_observer_unsafe(partial(self._on_exit, fiber, i))

    def _on_exit(self, fiber: Fiber[Any, Any], i: int, ex: Exit[B, E]) -> None:
        del self.fibers[fiber]
        self._record(i, ex)
        self._pump()

    def _record(self, i: int, ex: Exit[B, E]) -> None:
        if isinstance(ex, Success):
            if self.out is not None:
                self.out[i] = ex.value
        elif self.terminal is None:
            self.terminal = ex
        else:
            # The interrupts only report how the child was stopped.
            reasons = tuple(r for r in ex.cause.reasons if not isinstance(r, Interrupt))
            if reasons:
                self._fail(Cause(reasons))

    def _fail(self, cause: Cause[E]) -> None:
        first = self.terminal
        self.terminal = Failure(
            late_sibling_cause(first.cause, cause) if isinstance(first, Failure) else cause
        )


__all__ = ["for_each_into"]
