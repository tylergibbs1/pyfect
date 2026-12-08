"""The ``Supervisor`` protocol, the reference holding it and the guard the
fiber runtime calls it through, apart from ``pyfect.supervisor`` so the
runtime can read it without importing layers."""

from __future__ import annotations

import sys
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol, final

from pyfect.context import Reference

if TYPE_CHECKING:
    from pyfect._fiber import Fiber
    from pyfect.exit import Exit


class Supervisor(Protocol):
    """Receives the lifecycle events of the fibers created in a context that
    provides it through ``CurrentSupervisor`` (Effect's ``Supervisor``).

    - ``on_start`` is called when a fiber is created, before it runs.
      ``parent`` is the fiber that forked it, attached or daemon, and
      ``None`` for a root fiber (``run_fork`` and friends), even one started
      inside another fiber.
    - ``on_block`` is called when a fiber parks on a wait that did not
      complete at once; yielding is not blocking. ``blocked_on`` is what it
      waits on (see ``pyfect.supervisor``).
    - ``on_unblock`` is called when the fiber leaves that wait, because it
      completed or because the fiber was interrupted, before it runs again.
    - ``on_end`` is called once, when the fiber's exit is set.

    For each fiber, ``on_start`` comes first, then pairs of ``on_block`` and
    ``on_unblock``, then at most one ``on_end``, never while blocked. A
    child's ``on_start`` comes before its forker goes on, and a fiber's
    ``on_end`` before any fiber waiting on it is unblocked.

    The methods run inside the runtime, on the thread running the fiber.
    They may read the fiber and update the supervisor's own state, and must
    be cheap; they must not act on the runtime (interrupt, resume, fork, run
    effects). One that raises changes nothing: the error goes to
    ``sys.unraisablehook``, and the other supervisors are still called."""

    def on_start(self, fiber: Fiber[Any, Any], parent: Fiber[Any, Any] | None, /) -> None: ...

    def on_end(self, fiber: Fiber[Any, Any], exit: Exit[Any, Any], /) -> None: ...

    def on_block(self, fiber: Fiber[Any, Any], blocked_on: object | None, /) -> None: ...

    def on_unblock(self, fiber: Fiber[Any, Any], /) -> None: ...


class CurrentSupervisor(Reference["Supervisor | None"], key="effect/Supervisor"):
    """The supervisor the fibers created in this context report to; none by
    default (Effect's ``Supervisor`` reference). A fiber reads it once, when
    it is created. Providing it replaces the supervisor in place, and
    providing ``None`` opts a region's forks out; ``supervisor.layer`` and
    ``Effect.with_supervisor`` add one instead."""

    @classmethod
    def default(cls) -> Supervisor | None:
        return None


@final
class Combined:
    """Several supervisors, each called once, in order (``supervisor.combine``)."""

    __slots__ = ("members",)

    def __init__(self, members: tuple[Supervisor, ...]) -> None:
        self.members = members

    def on_start(self, fiber: Fiber[Any, Any], parent: Fiber[Any, Any] | None, /) -> None:
        for member in self.members:
            member.on_start(fiber, parent)

    def on_end(self, fiber: Fiber[Any, Any], exit: Exit[Any, Any], /) -> None:
        for member in self.members:
            member.on_end(fiber, exit)

    def on_block(self, fiber: Fiber[Any, Any], blocked_on: object | None, /) -> None:
        for member in self.members:
            member.on_block(fiber, blocked_on)

    def on_unblock(self, fiber: Fiber[Any, Any], /) -> None:
        for member in self.members:
            member.on_unblock(fiber)


def members_of(supervisor: Supervisor) -> tuple[Supervisor, ...]:
    return supervisor.members if isinstance(supervisor, Combined) else (supervisor,)


@final
class _Unraisable:
    """What ``sys.unraisablehook`` reads (``sys.UnraisableHookArgs``'s fields)."""

    __slots__ = ("err_msg", "exc_traceback", "exc_type", "exc_value", "object")

    def __init__(self, exc: Exception, hook: str, member: Supervisor) -> None:
        self.exc_type: type[BaseException] = type(exc)
        self.exc_value: BaseException | None = exc
        self.exc_traceback: TracebackType | None = exc.__traceback__
        self.err_msg: str | None = f"Exception ignored in supervisor {hook}"
        self.object: object = member


@final
class Guarded:
    """The supervisor a fiber calls: each member in turn, a raise from one
    reported to ``sys.unraisablehook`` and otherwise ignored, so the runtime's
    bookkeeping around the call (a child half forked, a wait half parked, an
    exit half delivered) always completes. Built once per context
    (``_RunView``); a fiber with no supervisor calls nothing."""

    __slots__ = ("members",)

    def __init__(self, supervisor: Supervisor) -> None:
        self.members = members_of(supervisor)

    def on_start(self, fiber: Fiber[Any, Any], parent: Fiber[Any, Any] | None) -> None:
        for member in self.members:
            try:
                member.on_start(fiber, parent)
            except Exception as exc:
                sys.unraisablehook(_Unraisable(exc, "on_start", member))

    def on_end(self, fiber: Fiber[Any, Any], exit: Exit[Any, Any]) -> None:
        for member in self.members:
            try:
                member.on_end(fiber, exit)
            except Exception as exc:
                sys.unraisablehook(_Unraisable(exc, "on_end", member))

    def on_block(self, fiber: Fiber[Any, Any], blocked_on: object | None) -> None:
        for member in self.members:
            try:
                member.on_block(fiber, blocked_on)
            except Exception as exc:
                sys.unraisablehook(_Unraisable(exc, "on_block", member))

    def on_unblock(self, fiber: Fiber[Any, Any]) -> None:
        for member in self.members:
            try:
                member.on_unblock(fiber)
            except Exception as exc:
                sys.unraisablehook(_Unraisable(exc, "on_unblock", member))
