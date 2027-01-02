"""A PostgreSQL server in the test's process that speaks just enough of the wire protocol to
connect and to answer extended queries, so a test can choose what the server says to one
message: ``FATAL`` with the socket left open, say, which no real server does on request.

``FakePg(answer)`` serves until its ``with`` block ends. ``answer(sql)`` is the reply to
``sql``'s ``Execute``: messages, messages the rest follows only later (``Then``), or an
``Ended``, after which the server says nothing more and waits for the client to hang up
(``client_closed``). A cancel request only runs ``on_cancel``: an ``answer`` still working on a
statement decides what the cancel does to it.
"""

from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Self

from _threaded_server import serving

_CANCEL_REQUEST = 80877102
_ENCRYPTION_REQUESTS = (80877103, 80877104)
"""``SSLRequest`` and ``GSSENCRequest``."""

type ErrorFields = Sequence[tuple[str, str]]
"""An ``ErrorResponse``'s fields: ``S`` and ``V`` (severity, as translated and not), ``C``
(SQLSTATE) and ``M`` (message)."""


def message(tag: str, body: bytes = b"") -> bytes:
    return tag.encode() + struct.pack("!I", len(body) + 4) + body


def error(fields: ErrorFields) -> bytes:
    return message("E", b"".join(f"{k}{v}\0".encode() for k, v in fields) + b"\0")


@dataclass(frozen=True)
class Ended:
    """The backend's last words: it is gone, but the socket stays open (or ``hangs_up``)."""

    said: bytes
    hangs_up: bool = False


@dataclass(frozen=True)
class Then:
    """An ``ErrorResponse``, and ``seconds`` later ``ended`` or, once the client's messages up
    to its ``Sync`` are skipped, ``ReadyForQuery``."""

    said: bytes
    seconds: float
    ended: Ended | None = None


type Reply = bytes | Then | Ended


def _is_select(sql: str) -> bool:
    return sql.split(maxsplit=1)[0].upper() == "SELECT"


def respond(sql: str) -> bytes:
    """One row for a ``SELECT``, just a command tag for anything else."""
    if not _is_select(sql):
        return message("C", sql.split(maxsplit=1)[0].upper().encode() + b"\0")
    return message("D", struct.pack("!Hi", 1, 1) + b"1") + message("C", b"SELECT 1\0")


_ROW_DESCRIPTION = message(
    "T", struct.pack("!H", 1) + b"value\0" + struct.pack("!IHIhih", 0, 0, 25, -1, -1, 0)
)
_SETS_TRANSACTION = {"BEGIN": True, "COMMIT": False, "ROLLBACK": False}
"""Whether a transaction is open after each of these."""
_PARAMETERS = {
    "server_version": "17.0",
    "client_encoding": "UTF8",
    "TimeZone": "UTC",
    "integer_datetimes": "on",
    "standard_conforming_strings": "on",
}


class _BackendEnded(Exception):
    """The session is over; its socket is not."""


class FakePg:
    """``on_parse(name, sql)`` and ``on_close(name)`` may end the session at a ``Parse`` or at
    the ``Close`` of a prepared statement. ``on_cancel()`` runs when a cancel request comes, on
    a thread of its own. ``ready_after`` is how many seconds after a ``Sync`` its
    ``ReadyForQuery`` leaves, as from a server far away."""

    def __init__(
        self,
        answer: Callable[[str], Reply] = respond,
        *,
        on_parse: Callable[[str, str], Ended | None] = lambda name, sql: None,
        on_close: Callable[[str], Ended | None] = lambda name: None,
        on_cancel: Callable[[], None] = lambda: None,
        ready_after: float = 0.0,
    ) -> None:
        self._answer = answer
        self._on_parse = on_parse
        self._on_close = on_close
        self._on_cancel = on_cancel
        self._ready_after = ready_after
        self._stack = contextlib.ExitStack()
        self._sessions: list[socket.socket] = []
        self.client_closed = threading.Event()
        """Set once a session's socket has closed, which the server never does first unless
        its reply ``hangs_up``."""
        self.received: list[str] = []
        """The tags of the messages the sessions sent, all of them once ``client_closed``."""
        self.port = 0

    @property
    def connections(self) -> int:
        """How many sessions have connected."""
        return len(self._sessions)

    def __enter__(self) -> Self:
        self.port = self._stack.enter_context(serving(self._serve)).port
        return self

    def __exit__(self, *exc: object) -> None:
        self._stack.close()

    def end_idle(self, said: bytes) -> None:
        """End the latest session, which runs no statement."""
        self._sessions[-1].sendall(said)

    def _serve(self, conn: socket.socket, stopping: threading.Event) -> None:
        if not self._start(conn):
            return
        self._sessions.append(conn)
        try:
            session = _Session(conn, self._answer, self._on_parse, self._on_close)
            session.run(self.received, self._ready_after)
        except _BackendEnded:
            while conn.recv(65536):
                pass
        except EOFError:
            pass
        finally:
            self.client_closed.set()

    def _start(self, conn: socket.socket) -> bool:
        """Answer the startup message; False for a cancel request, which gets no answer."""
        while True:
            body = _read(conn, struct.unpack("!I", _read(conn, 4))[0] - 4)
            (code,) = struct.unpack("!I", body[:4])
            if code == _CANCEL_REQUEST:
                self._on_cancel()
                return False
            if code not in _ENCRYPTION_REQUESTS:
                break
            conn.sendall(b"N")
        parameters = (message("S", f"{k}\0{v}\0".encode()) for k, v in _PARAMETERS.items())
        key = message("K", struct.pack("!II", 4000 + self.connections, 1))
        ready = message("Z", b"I")
        conn.sendall(message("R", struct.pack("!I", 0)) + b"".join(parameters) + key + ready)
        return True


class _Session:
    """The extended query protocol on one connection."""

    def __init__(
        self,
        conn: socket.socket,
        answer: Callable[[str], Reply],
        on_parse: Callable[[str, str], Ended | None],
        on_close: Callable[[str], Ended | None],
    ) -> None:
        self._conn = conn
        self._answer = answer
        self._on_parse = on_parse
        self._on_close = on_close
        self._statements: dict[str, str] = {}
        self._portal = ""
        self._skipping = False
        """After an error, up to the next ``Sync``."""
        self._in_transaction = False
        self._out = b""

    def run(self, received: list[str], ready_after: float) -> None:
        while True:
            tag = _read(self._conn, 1)
            body = _read(self._conn, struct.unpack("!I", _read(self._conn, 4))[0] - 4)
            received.append(tag.decode())
            if tag == b"X":
                return
            if tag == b"S":
                self._skipping = False
                time.sleep(ready_after)
                self._out += message("Z", b"T" if self._in_transaction else b"I")
                self._flush()
            elif tag == b"H":
                self._flush()
            elif not self._skipping:
                self._handle(tag, body)

    def _handle(self, tag: bytes, body: bytes) -> None:
        if tag == b"P":
            name, sql, _ = body.split(b"\0", 2)
            self._statements[name.decode()] = sql.decode()
            self._end_if(self._on_parse(name.decode(), sql.decode()))
            self._out += message("1")
        elif tag == b"B":
            self._portal = self._statements[body.split(b"\0", 2)[1].decode()]
            self._out += message("2")
        elif tag == b"D":
            sql = self._portal
            if body[:1] == b"S":
                sql = self._statements[body[1:-1].decode()]
                self._out += message("t", struct.pack("!H", 0))
            self._out += _ROW_DESCRIPTION if _is_select(sql) else message("n")
        elif tag == b"E":
            self._reply(self._answer(self._portal))
            if not self._skipping and self._portal in _SETS_TRANSACTION:
                self._in_transaction = _SETS_TRANSACTION[self._portal]
        elif tag == b"C":
            self._end_if(self._on_close(body[1:-1].decode()))
            self._out += message("3")

    def _reply(self, reply: Reply) -> None:
        if isinstance(reply, bytes):
            self._out += reply
            return
        if isinstance(reply, Then):
            self._out += reply.said
            self._flush()
            time.sleep(reply.seconds)
            self._end_if(reply.ended)
            self._skipping = True
            return
        self._end_if(reply)

    def _end_if(self, ended: Ended | None) -> None:
        if ended is not None:
            self._out += ended.said
            self._flush()
            raise EOFError if ended.hangs_up else _BackendEnded

    def _flush(self) -> None:
        self._conn.sendall(self._out)
        self._out = b""


def _read(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data
