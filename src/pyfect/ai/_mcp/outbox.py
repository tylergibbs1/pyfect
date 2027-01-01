"""The notifications on their way to one reader: a client's one output, or
one event stream.

A reader that keeps up gets each at once. For one that fell behind they wait
here, in order, and one fiber sends them, so a reader that stopped reading
holds up nobody else. One that says the same as another still waiting takes
its place: a slow reader learns once that a resource changed, not once per
change.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable

from pyfect._core import Effect
from pyfect.ai.mcp_schema import JsonObject
from pyfect.deferred import Deferred
from pyfect.effect import gen, succeed, suspend

_VOID: Effect[None] = succeed(None)


class Outbox:
    def __init__(self, send: Callable[[JsonObject], Effect[None]]) -> None:
        self._send = send
        self._waiting: dict[Hashable, Effect[object]] = {}
        self._sending = False

    def put(self, key: Hashable, message: JsonObject) -> Effect[None]:
        """Send ``message`` after what waits, or in place of what waits under
        ``key``. Done once it is queued."""
        sent = self._send(message)

        def queued() -> Effect[None]:
            self._waiting[key] = sent
            if self._sending:
                return _VOID
            self._sending = True
            return self._drain().fork_daemon(start_immediately=True).as_void()

        # Whole once begun: later messages count on the fiber it starts.
        return suspend(queued).uninterruptible()

    def drop(self, key: Hashable) -> None:
        """Forget the message waiting under ``key``."""
        self._waiting.pop(key, None)

    @property
    def settled(self) -> Effect[None]:
        """Wait until what is here now was sent."""

        def waited() -> Effect[None]:
            if not self._sending:
                return _VOID
            turn = Deferred[None]()
            self._waiting[turn] = turn.succeed(None)
            return turn.wait()

        return suspend(waited)

    def _drain(self) -> Effect[None]:
        @gen
        def run():
            while self._waiting:
                # A copy: what is put meanwhile goes after these.
                for key in list(self._waiting):
                    sent = self._waiting.pop(key, None)
                    if sent is not None:
                        yield from sent.exit()
            self._sending = False

        return run


__all__ = ["Outbox"]
