"""The Streamable HTTP transport's sessions, bounded.

Any peer the Origin check admits can open a session, so the table has a
limit, at which the session unused for the longest makes room for a new one.
A session idle past its timeout is dropped too, and the message that opens it
is read under a smaller size limit: Effect has neither (see PARITY.md). One
serving a POST is kept until its response has been sent.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from pyfect import byte_size
from pyfect._core import Effect
from pyfect.ai._mcp.core import McpServerService
from pyfect.ai._mcp.dispatch import Connection
from pyfect.byte_size import ByteSize
from pyfect.duration import Duration, from_input_unsafe
from pyfect.duration import Input as DurationInput
from pyfect.effect import fail, succeed
from pyfect.errors import IllegalArgumentError

DEFAULT_MAX_SESSIONS = 10_000
DEFAULT_IDLE_TIMEOUT: DurationInput = "30 minutes"
DEFAULT_MAX_MESSAGE_BYTES: byte_size.Input = "4 MiB"
DEFAULT_MAX_INITIALIZE_BYTES: byte_size.Input = "64 KiB"


@dataclass(frozen=True)
class Limits:
    """Parsed by ``limits``: every field is positive."""

    max_sessions: int | None
    """``None`` for no limit."""
    idle_timeout: Duration
    max_message_bytes: ByteSize
    max_initialize_bytes: ByteSize
    """The ``initialize`` that opens a session: the session keeps what it
    decodes to for its whole life."""


def _positive_size(name: str, value: byte_size.Input) -> ByteSize | IllegalArgumentError:
    size = byte_size.from_input(value)
    if size is None or byte_size.is_zero(size):
        return IllegalArgumentError(f"{name} must be a positive byte size, got {value!r}")
    return size


def _capacity(value: object) -> int | IllegalArgumentError | None:
    if value == "unbounded":
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return IllegalArgumentError(
        f'max_sessions must be a positive whole number or "unbounded", got {value!r}'
    )


def limits(
    max_sessions: int | Literal["unbounded"],
    idle_timeout: DurationInput,
    max_message_bytes: byte_size.Input,
    max_initialize_bytes: byte_size.Input = DEFAULT_MAX_INITIALIZE_BYTES,
) -> Effect[Limits, IllegalArgumentError]:
    capacity = _capacity(max_sessions)
    if isinstance(capacity, IllegalArgumentError):
        return fail(capacity)
    timeout = from_input_unsafe(idle_timeout)
    if not timeout.is_positive():
        return fail(
            IllegalArgumentError(f"session_idle_timeout must be positive, got {idle_timeout!r}")
        )
    size = _positive_size("max_message_bytes", max_message_bytes)
    if isinstance(size, IllegalArgumentError):
        return fail(size)
    initialize = _positive_size("max_initialize_bytes", max_initialize_bytes)
    if isinstance(initialize, IllegalArgumentError):
        return fail(initialize)
    return succeed(Limits(capacity, timeout, size, initialize))


@dataclass
class _Entry:
    connection: Connection
    last_used: float
    posts: int = 0
    """The POSTs whose response has not been sent yet."""


class Table:
    """Sessions by id, the one unused for the longest first. Times are the clock's
    monotonic seconds."""

    def __init__(self, server: McpServerService, limits: Limits) -> None:
        self._server = server
        self.limits = limits
        self._entries = OrderedDict[str, _Entry]()

    def _expired(self, entry: _Entry, now: float) -> bool:
        timeout = self.limits.idle_timeout
        return (
            entry.posts == 0
            and timeout.is_finite()
            and now - entry.last_used > timeout.to_seconds()
        )

    def _drop(self, session_id: str) -> Connection:
        connection = self._entries.pop(session_id).connection
        self._server.disconnect(connection.client_id)
        return connection

    def sweep(self, now: float) -> list[Connection]:
        """Drop the expired sessions; the caller closes what is returned."""
        expired = [id for id, entry in self._entries.items() if self._expired(entry, now)]
        return [self._drop(id) for id in expired]

    def expire(self, session_id: str, now: float) -> Connection | None:
        """Drop the session if it has expired; the caller closes it."""
        entry = self._entries.get(session_id)
        return self._drop(session_id) if entry is not None and self._expired(entry, now) else None

    def open(self, session_id: str, connection: Connection, now: float) -> list[Connection]:
        """Add a session. At the limit the idle ones unused for the longest make room; the
        caller closes what is returned. With none idle the table goes over its limit, and
        a later ``open`` drops the surplus."""
        limit = self.limits.max_sessions
        surplus = 0 if limit is None else max(0, len(self._entries) + 1 - limit)
        idle = (id for id, entry in self._entries.items() if entry.posts == 0)
        evicted = [self._drop(id) for id in list(islice(idle, surplus))]
        self._entries[session_id] = _Entry(connection, now)
        self._server.connect(connection)
        return evicted

    def get(self, session_id: str) -> Connection | None:
        entry = self._entries.get(session_id)
        return None if entry is None else entry.connection

    def start_post(self, session_id: str) -> None:
        self._entries[session_id].posts += 1

    def end_post(self, session_id: str, now: float) -> None:
        entry = self._entries.get(session_id)
        if entry is not None:
            entry.posts -= 1
            entry.last_used = now
            if entry.posts == 0:
                self._entries.move_to_end(session_id)

    def pop(self, session_id: str) -> Connection | None:
        return self._drop(session_id) if session_id in self._entries else None


class Hold:
    """One POST's claim on the session it uses or opens: that one neither expires nor makes
    room for another until the claim is released. Made before the session is known, so its
    release can be arranged first."""

    def __init__(self, table: Table) -> None:
        self._table = table
        self._session_id: str | None = None

    def take(self, session_id: str) -> None:
        self._table.start_post(session_id)
        self._session_id = session_id

    def release(self, now: float) -> None:
        if self._session_id is not None:
            self._table.end_post(self._session_id, now)
