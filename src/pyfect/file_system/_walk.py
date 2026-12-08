"""What both ``FileSystem.glob`` walks share (Effect's ``internal/glob.ts``, file system
walk): path joining, the errors a walk skips, and running subdirectory walks in forked
fibers while slots are free."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pyfect import exit as exit_
from pyfect._core import Effect
from pyfect.cause import Cause
from pyfect.deferred import Deferred
from pyfect.effect import sync
from pyfect.platform_error import BadResource, NotFound, PermissionDenied, PlatformError, Unknown

CONCURRENCY = 16
"""Directory reads in flight across one walk, and entries resolved at once."""


def join(parent: str, name: str) -> str:
    if parent == "":
        return "/" if name == "" else name
    return parent + name if parent.endswith("/") else f"{parent}/{name}"


def is_missing(error: PlatformError) -> bool:
    return isinstance(error.reason, (NotFound, BadResource))


def is_ignorable(error: PlatformError) -> bool:
    return is_missing(error) or isinstance(error.reason, PermissionDenied)


def is_not_link(error: PlatformError) -> bool:
    # Node reports `readlink` of a path that is no link (EINVAL) as "Unknown"
    return is_ignorable(error) or isinstance(error.reason, Unknown)


def is_not_found(error: PlatformError) -> bool:
    return isinstance(error.reason, NotFound)


def identity[A](effect: A) -> A:
    return effect


def store[A](items: list[A | None], index: int) -> Callable[[A | None], None]:
    def put(item: A | None) -> None:
        items[index] = item

    return put


class Forks:
    """The slots and failure signal one walk's forked directory walks share. A forked
    walk's failure ends the whole walk through ``failed``, even while its parent walks
    another subdirectory inline; once the root walk is finishing, forked walks only exit
    because it interrupts them."""

    def __init__(self) -> None:
        self.slots = CONCURRENCY
        self.finishing = False
        self.failed = Deferred[Any, PlatformError]()

    def run(self, root: Effect[list[str], PlatformError]) -> Effect[list[str], PlatformError]:
        """The root walk; the losing side is interrupted with every fiber it forked."""
        return root.ensuring(sync(self._finish)).race_first(self.failed.wait())

    def _finish(self) -> None:
        self.finishing = True

    def fork(self, walk: Effect[list[str], PlatformError]) -> Effect[Any]:
        """Walk a subdirectory in a child fiber; the caller has taken a slot."""

        def report(cause: Cause[PlatformError]) -> Effect[None]:
            def done() -> None:
                if not self.finishing:
                    self.failed.done_unsafe(exit_.fail_cause(cause))

            return sync(done)

        def free() -> None:
            self.slots += 1

        return walk.on_error(report).ensuring(sync(free)).fork()
