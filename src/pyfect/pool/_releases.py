"""The releases a pool has started, which its shutdown waits for."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import sys
from typing import Final

from pyfect._core import Effect, _Succeed
from pyfect.semaphore import Semaphore

_ALL: Final = sys.maxsize
_VOID: Effect[None] = _Succeed(None)


class Releases:
    """Counts the releases in progress. An item leaves the pool as its release
    starts, so shutdown cannot find it there."""

    __slots__ = ("_permits",)

    def __init__(self) -> None:
        self._permits = Semaphore(_ALL)

    def during(self, release: Effect[None]) -> Effect[None]:
        """``release``, counted from before it takes the item out of the pool until
        it ends; not interrupted before it starts."""
        return self._permits.with_permits(release).uninterruptible()

    def expect(self) -> Effect[object]:
        """Count a release that starts later, when its item comes back; its end
        is ``expected``."""
        return self._permits.take(1)

    def expected(self, release: Effect[None]) -> Effect[None]:
        """The ``release`` one ``expect`` counted."""
        return release.ensuring(self._permits.release(1))

    def wait_all(self) -> Effect[None]:
        """Wait until no release is in progress. One that starts later, an
        ``invalidate`` that raced with the shutdown, still runs."""
        return self._permits.with_permits(_VOID, _ALL)
