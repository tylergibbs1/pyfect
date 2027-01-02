"""A psycopg ``AsyncConnection`` and what runs on it. Every coroutine here
runs on the psycopg loop (``_loop``); fibers reach them through
``_loop.call``.

Statements are sent with the extended query protocol, so a text holding
several statements fails as PostgreSQL's prepared statements do, and use
PostgreSQL's own ``$1`` placeholders (psycopg's raw cursors). A statement
whose result has an anonymous record runs in binary (``_records``).

While anyone listens, a pump task reads notifications with
``notifies()``; a statement stops the pump first (psycopg keeps the
notifications that arrive meanwhile) and starts it again when done.

A backend that ends with ``FATAL`` or ``PANIC`` never sends the
``ReadyForQuery`` that psycopg reads up to after every error, so the
connection is closed as soon as such an error is read, whether or not the
server closes its end.

Each connection is touched only on the SQL loop thread. Every operation
takes it from ``Session._using``; ``close`` shuts the socket down, waits
for the statements still in flight to end, and only then closes the
connection. What fibers read (``closed``, ``idle``, ``aborted``) is a
snapshot taken on the loop after each operation.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, LiteralString, NoReturn, cast

import psycopg
from psycopg import AsyncRawCursor, pq, waiting
from psycopg.generators import fetch, fetch_many, send
from psycopg.rows import dict_row, tuple_row

from pyfect._digits import parse_digits
from pyfect._js import text_encode
from pyfect._subscriber_queue import FellBehind
from pyfect.sql.pg import _records

if TYPE_CHECKING:
    from psycopg._queries import PostgresQuery
    from psycopg.abc import Params, PQGen, Query
    from psycopg.adapt import AdaptersMap
    from psycopg.pq.abc import PGconn, PGresult

_CANCEL_TIMEOUT = 5.0
_DRAIN_TIMEOUT = 5.0
_ABORT_GRACE = 0.01
"""How long an abandoned stream may take to end on its own before it is cancelled."""
_QUERY_CANCELED = "57014"
_STREAM_CHUNK = 128
_ACTIVE = pq.TransactionStatus.ACTIVE
_STALE_PREPARED = frozenset(("26000", "0A000"))
_STATEMENT_NAME = re.compile(r'"([^"]+)"')
_BACKEND_ENDED = frozenset(("FATAL", "PANIC"))
"""The severities of an error that ends the backend."""


def _forget_prepared(conn: psycopg.AsyncConnection[Any], error: psycopg.Error) -> bool:
    """Drop the prepared statement ``error`` reports stale from psycopg's cache,
    so the next execution parses it again; whether one was dropped. ``26000``
    names the statement; ``0A000`` does not, so it forgets them all (psycopg
    then deallocates them after the next statement that succeeds)."""
    # psycopg exposes no eviction; its cache maps each query to its name.
    cast("_Connection", conn).result_formats.clear()
    manager: Any = conn._prepared
    names: dict[Any, bytes] = manager._names
    if error.sqlstate == "0A000":
        return bool(manager.clear())
    found = _STATEMENT_NAME.search(error.diag.message_primary or "")
    if found is None:
        return False
    name = text_encode(found.group(1))
    for key, prepared in list(names.items()):
        if prepared == name:
            del names[key]
            return True
    return False


def _text(sql: str) -> LiteralString:
    """psycopg types query text as ``LiteralString``; the text here was
    compiled from the client's templates (or ``unsafe``, which says so)."""
    return cast("LiteralString", sql)


def _ended_backend(diagnostic: psycopg.errors.Diagnostic) -> bool:
    # Before 9.6 PostgreSQL sent only the severity in the server's language.
    severity = diagnostic.severity_nonlocalized or diagnostic.severity
    return severity in _BACKEND_ENDED


def _raise_if_ended(pgconn: PGconn, result: PGresult, encoding: str) -> None:
    """Raise the error ``result`` holds if it ended the backend, closing the
    connection first."""
    if result.status == pq.ExecStatus.FATAL_ERROR:
        error = psycopg.errors.error_from_result(result, encoding=encoding)
        if _ended_backend(error.diag):
            pgconn.finish()
            raise error


def _read_to_ready(pgconn: PGconn, encoding: str) -> PQGen[None]:
    """Read what follows an error, up to ``ReadyForQuery``."""
    while True:
        try:
            result = yield from fetch(pgconn)
        except psycopg.Error:
            return  # The connection failed; the error read before says more.
        if result is None:
            return
        _raise_if_ended(pgconn, result, encoding)


def _reading_errors_at_once[A](pgconn: PGconn, encoding: str, running: PQGen[A]) -> PQGen[A]:
    """``running``, a psycopg generator that runs statements outside a pipeline,
    except that it learns what an error is before ``ReadyForQuery`` follows.

    psycopg keeps an error it read to itself until then, but gives it up when the
    connection fails meanwhile. So it is told that the connection failed: an error
    that ended the backend then closes the connection, and after any other the
    rest is read here."""
    told = False
    try:
        wanted = next(running)
        while True:
            message = pgconn.error_message if wanted == waiting.Wait.R else b""
            if message and not pgconn.pipeline_status:
                told = True
                wanted = running.throw(psycopg.OperationalError(message.decode(errors="replace")))
            wanted = running.send((yield wanted))
    except StopIteration as done:
        return cast("A", done.value)
    except psycopg.Error as error:
        if _ended_backend(error.diag):
            pgconn.finish()
        elif told:
            yield from _read_to_ready(pgconn, encoding)
        raise


class _Pipeline(psycopg.AsyncPipeline):
    """A pipeline whose last message is always a ``Sync``. psycopg's own sends a
    ``Flush`` after it if the answer is not there yet, and PostgreSQL, which starts
    ``idle_in_transaction_session_timeout`` as it answers a ``Sync``, stops it at the next
    message: an open transaction would be left without it."""

    def _exit_gen(self) -> PQGen[None]:
        try:
            self._enqueue_sync()
            yield from self._communicate_gen()
        finally:
            yield from self._fetch_gen(flush=False)


class _Connection(psycopg.AsyncConnection[Any]):
    """A connection that remembers its statements' result formats, and whose
    pipelines are ``_Pipeline``s."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.result_formats = _records.ResultFormats()

    @contextlib.asynccontextmanager
    async def pipeline(self) -> AsyncGenerator[psycopg.AsyncPipeline]:
        if self._pipeline is None:
            self._pipeline = _Pipeline(self)
        async with super().pipeline() as pipeline:
            yield pipeline


class _ExtendedCursor(AsyncRawCursor[Any]):
    """A raw cursor that always uses the extended query protocol, as
    PostgreSQL's prepared statements do (psycopg sends a statement without
    parameters as a simple query, which runs several statements), and asks
    for binary results when the statement returns records. An error that ended
    the backend closes the connection as soon as it is read."""

    def _execute_gen(
        self,
        query: Query,
        params: Params | None = None,
        *,
        prepare: bool | None = None,
        binary: bool | None = None,
    ) -> PQGen[None]:
        running = super()._execute_gen(query, params, prepare=prepare, binary=binary)
        yield from _reading_errors_at_once(self._pgconn, self._encoding, running)

    def _raise_for_result(self, result: PGresult) -> NoReturn:
        # Reached with a stream's or a pipeline's error before what follows it is read.
        _raise_if_ended(self._pgconn, result, self._encoding)
        super()._raise_for_result(result)

    def _execute_send(
        self, query: Any, *, force_extended: bool = False, binary: bool | None = None
    ) -> None:
        super()._execute_send(query, force_extended=True, binary=binary)

    def _maybe_prepare_gen(
        self, pgq: PostgresQuery, *, prepare: bool | None = None, binary: bool | None = None
    ) -> PQGen[None]:
        if binary is None and (yield from self._records_gen(pgq)):
            binary = True
        yield from super()._maybe_prepare_gen(pgq, prepare=prepare, binary=binary)

    def _stream_send_gen(
        self, query: Query, params: Params | None = None, *, binary: bool | None = None, size: int
    ) -> PQGen[None]:
        if binary is None:
            yield from self._start_query(query)
            if (yield from self._records_gen(self._convert_query(query, params))):
                binary = True
        yield from super()._stream_send_gen(query, params, binary=binary, size=size)

    def _records_gen(self, pgq: PostgresQuery) -> PQGen[bool]:
        """Whether ``pgq`` should run in binary (``_records.wants_binary``):
        the first time, PostgreSQL describes it as an unnamed statement. A
        statement that does not parse fails here, as it would when run."""
        formats = cast("_Connection", self._conn).result_formats
        key = (pgq.query, tuple(pgq.types))
        binary = formats.get(key)
        if binary is not None:
            return binary
        described = yield from _describe_gen(self._pgconn, pgq, self._encoding)
        oids = [described.ftype(i) for i in range(described.nfields)]
        binary = _records.wants_binary(self.adapters, oids)
        formats.put(key, binary)
        return binary


def _describe_gen(pgconn: PGconn, pgq: PostgresQuery, encoding: str) -> PQGen[PGresult]:
    """PostgreSQL's description of ``pgq`` parsed as the unnamed statement,
    which the statement's own run parses again. Parse and describe go in one
    pipeline, under one ``Sync``, so a pooler that moves the session between
    transactions cannot move it between the two."""
    pgconn.enter_pipeline_mode()
    try:
        pgconn.send_prepare(b"", pgq.query, param_types=pgq.types)
        pgconn.send_describe_prepared(b"")
        pgconn.pipeline_sync()
        yield from send(pgconn)
        parsed = yield from fetch_many(pgconn)
        described = yield from fetch_many(pgconn)
        for result in (*parsed, *described):
            _raise_if_ended(pgconn, result, encoding)
        yield from fetch_many(pgconn)  # the Sync's
    except BaseException:
        # Results still pending (a lost connection) keep the pipeline open;
        # the error that stopped it is the one to report.
        with contextlib.suppress(psycopg.Error):
            pgconn.exit_pipeline_mode()
        raise
    pgconn.exit_pipeline_mode()
    for result in (*parsed, *described):
        if result.status == pq.ExecStatus.FATAL_ERROR:
            raise psycopg.errors.error_from_result(result, encoding=encoding)
    return described[0]


@dataclass(frozen=True, slots=True)
class Field:
    """A result column: its name and type OID."""

    name: str
    data_type_id: int


@dataclass(frozen=True, slots=True)
class Result:
    """What a statement gave: its command tag (``command``, ``row_count``,
    ``oid`` for ``INSERT``), its rows by column name, and its columns."""

    command: str
    row_count: int
    oid: int | None
    rows: list[dict[str, Any]]
    fields: tuple[Field, ...]


@dataclass(frozen=True, slots=True)
class TextResult:
    """``query_text_values``' result: the command tag, the columns, and
    rows of each value as PostgreSQL's text (``None`` for ``NULL``)."""

    command: str
    row_count: int
    oid: int | None
    fields: tuple[Field, ...]
    values: list[tuple[str | None, ...]]


@dataclass(frozen=True, slots=True)
class Notification:
    """A ``NOTIFY`` received on ``channel``, sent by the session
    ``process_id``."""

    process_id: int
    channel: str
    payload: str


async def _result_of(cursor: psycopg.AsyncCursor[dict[str, Any]]) -> Result:
    rows = await cursor.fetchall() if cursor.description is not None else []
    command, count, oid = parse_command_tag(cursor.statusmessage or "")
    fields = tuple(Field(c.name, c.type_code) for c in cursor.description or ())
    return Result(command, count, oid, rows, fields)


def parse_command_tag(tag: str) -> tuple[str, int, int | None]:
    """``(command, row_count, oid)`` from a command tag such as
    ``"INSERT 0 1"``."""
    command, space, rest = tag.partition(" ")
    if not space:
        return tag, 0, None
    first, second_space, last = rest.partition(" ")
    if command == "INSERT" and second_space:
        return command, int(last), int(first)
    count = last if second_space else first
    return command, parse_digits(count) or 0, None


class Session:
    """One PostgreSQL session."""

    __slots__ = (
        "_busy",
        "_cancel_pending",
        "_closed",
        "_closing",
        "_conn",
        "_failure",
        "_fatal",
        "_operations",
        "_pump",
        "_retire",
        "_subscribers",
        "_transaction",
        "_unconfirmed",
        "prepare",
        "process_id",
    )

    def __init__(self, conn: psycopg.AsyncConnection[Any], prepare: bool) -> None:
        self._conn = conn
        self.prepare = prepare
        self.process_id: int = conn.info.backend_pid
        """The backend's process id, fixed at connect."""
        self._retire = False
        self._unconfirmed = False
        self._cancel_pending = False
        self._busy = 0
        self._failure: BaseException | None = None
        self._pump: asyncio.Task[None] | None = None
        self._subscribers: dict[str, set[Mailbox]] = {}
        self._fatal: tuple[str, str] | None = None
        self._operations: set[asyncio.Task[Any]] = set()
        """The tasks inside ``_using``."""
        self._closing = False
        self._closed = False
        self._transaction = pq.TransactionStatus.UNKNOWN
        conn.add_notice_handler(self._on_notice)
        self._observe()

    def _observe(self) -> None:
        """Snapshot the connection's state for readers on other threads."""
        self._closed = self._conn.closed
        self._transaction = self._conn.pgconn.transaction_status

    @contextlib.asynccontextmanager
    async def _using(self) -> AsyncGenerator[psycopg.AsyncConnection[Any]]:
        """The connection, for one operation of the current task; ``close``
        waits for the operation to end before closing it. Not nested."""
        if self._closing:
            raise self.closed_error()
        task = asyncio.current_task()
        assert task is not None and task not in self._operations
        self._operations.add(task)
        try:
            yield self._conn
        finally:
            self._operations.discard(task)
            self._observe()

    def _statement_active(self) -> bool:
        """Whether a statement runs now (read live, on the loop)."""
        return self._conn.pgconn.transaction_status == _ACTIVE

    async def _send_cancel(self) -> None:
        """Ask PostgreSQL to cancel what runs now, on a connection of its
        own (libpq's cancel connection copies what it needs)."""
        with contextlib.suppress(Exception):
            await self._conn.cancel_safe(timeout=_CANCEL_TIMEOUT)

    @staticmethod
    async def connect(
        params: dict[str, str], password: str | None, types: AdaptersMap | None, cache: int
    ) -> Session:
        kwargs: dict[str, Any] = dict(params)
        if password is not None:
            kwargs["password"] = password
        conn = await _Connection.connect(
            autocommit=True,
            prepare_threshold=None if cache == 0 else 5,
            context=types,
            cursor_factory=_ExtendedCursor,
            **kwargs,
        )
        if cache > 0:
            conn.prepared_max = cache
        _records.install(conn.adapters)
        return Session(conn, cache > 0)

    def _on_notice(self, diagnostic: psycopg.errors.Diagnostic) -> None:
        # libpq reports an ErrorResponse that arrives between statements
        # (a FATAL before the server hangs up) as a notice. The diagnostic
        # is only readable during the call.
        sqlstate = diagnostic.sqlstate
        if _ended_backend(diagnostic) and sqlstate is not None:
            self._fatal = self._fatal or (sqlstate, diagnostic.message_primary or "")
            # libpq is still reading, so the connection cannot be closed from here:
            # shutting its socket down fails the read that follows (the pump's).
            self._shut_down_socket()

    def explain(self, error: BaseException) -> BaseException:
        """``error``, or for a lost connection the server's FATAL error
        that came before it."""
        fatal = self._fatal
        if (
            fatal is None
            or not isinstance(error, psycopg.OperationalError)
            or error.sqlstate is not None
        ):
            return error
        sqlstate, message = fatal
        explained = psycopg.errors.lookup(sqlstate)(message)
        explained.__cause__ = error
        return explained

    def closed_error(self) -> BaseException:
        """What a statement of a closed session fails with."""
        return self.explain(psycopg.OperationalError("the connection is closed"))

    @property
    def retire(self) -> bool:
        """Whether a pool should replace the session: a cancel was not
        confirmed, so a late one could hit its next statement."""
        return self._retire or self._cancel_pending

    @property
    def cancel_unconfirmed(self) -> bool:
        """A cancel sent for a statement (or an abandoned stream) was not
        confirmed by ``57014``, so it may still hit the next one."""
        return self._unconfirmed or self._cancel_pending

    @property
    def closed(self) -> bool:
        """Closed, or closing: from ``close``'s first step on, while it
        waits for the operations still using the connection."""
        return self._closing or self._closed

    @property
    def idle(self) -> bool:
        """No transaction is open (the latest ``ReadyForQuery`` said so)."""
        return self._transaction == pq.TransactionStatus.IDLE

    @property
    def aborted(self) -> bool:
        """A failed transaction is open: every statement but ``ROLLBACK``
        fails."""
        return self._transaction == pq.TransactionStatus.INERROR

    # --- statements -----------------------------------------------------------

    async def _exclusive[A](
        self,
        run: Callable[[psycopg.AsyncConnection[Any]], Awaitable[A]],
        *,
        reparse_stale: bool = True,
    ) -> A:
        """Run a statement with the pump stopped."""
        self._busy += 1
        self._failure = None
        try:
            await self._stop_pump()
            async with self._using() as conn:
                if not reparse_stale:
                    return await run(conn)
                return await self._reparsing_stale(conn, run)
        except BaseException as failure:
            explained = self.explain(failure)
            self._failure = explained
            if isinstance(explained, psycopg.Error) and explained.sqlstate == _QUERY_CANCELED:
                self._cancel_pending = False
            if explained is failure:
                raise
            raise explained from failure
        finally:
            self._busy -= 1
            self._start_pump()

    async def query(self, sql: str, params: Sequence[object], prepare: bool) -> Result:
        async def run(conn: psycopg.AsyncConnection[Any]) -> Result:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute(_text(sql), params, prepare=prepare and self.prepare)
                return await _result_of(cursor)

        return await self._exclusive(run)

    async def batch(self, statements: Sequence[tuple[str, Sequence[object]]]) -> list[Result]:
        """Each statement's result, from one pipeline closed by a single
        ``Sync``: PostgreSQL runs them as one implicit transaction (outside
        an open one), so a failing statement keeps nothing and its error is
        the batch's. The statements run unnamed, never prepared or retried,
        with text results (an anonymous record comes back as text)."""

        async def run(conn: psycopg.AsyncConnection[Any]) -> list[Result]:
            cursors: list[psycopg.AsyncCursor[dict[str, Any]]] = []
            try:
                async with conn.pipeline() as pipeline:
                    for sql, params in statements:
                        cursor = conn.cursor(row_factory=dict_row)
                        cursors.append(cursor)
                        await cursor.execute(_text(sql), params, prepare=False, binary=False)
                    await pipeline.sync()
                return [await _result_of(cursor) for cursor in cursors]
            finally:
                for cursor in cursors:
                    await cursor.close()

        return await self._exclusive(run, reparse_stale=False)

    async def query_values(
        self, sql: str, params: Sequence[object], prepare: bool
    ) -> list[tuple[Any, ...]]:
        async def run(conn: psycopg.AsyncConnection[Any]) -> list[tuple[Any, ...]]:
            async with conn.cursor(row_factory=tuple_row) as cursor:
                await cursor.execute(_text(sql), params, prepare=prepare and self.prepare)
                return await cursor.fetchall() if cursor.description is not None else []

        return await self._exclusive(run)

    async def query_text_values(
        self, sql: str, params: Sequence[object], prepare: bool
    ) -> TextResult:
        async def run(conn: psycopg.AsyncConnection[Any]) -> TextResult:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    _text(sql), params, prepare=prepare and self.prepare, binary=False
                )
                result = cursor.pgresult
                encoding = conn.info.encoding
                values: list[tuple[str | None, ...]] = []
                if result is not None and cursor.description is not None:
                    for row in range(result.ntuples):
                        cells = (result.get_value(row, column) for column in range(result.nfields))
                        values.append(
                            tuple(None if c is None else bytes(c).decode(encoding) for c in cells)
                        )
                command, count, oid = parse_command_tag(cursor.statusmessage or "")
                fields = tuple(Field(c.name, c.type_code) for c in cursor.description or ())
                return TextResult(command, count, oid, fields, values)

        return await self._exclusive(run)

    async def _reparsing_stale[A](
        self,
        conn: psycopg.AsyncConnection[Any],
        run: Callable[[psycopg.AsyncConnection[Any]], Awaitable[A]],
    ) -> A:
        """``run()``; a prepared statement the backend no longer holds (a pooler
        moved the session, ``26000``) or whose plan no longer fits (``0A000``) is
        forgotten, and run again unless that would be in an aborted transaction,
        where it would only hide the error behind ``25P02``."""
        try:
            return await run(conn)
        except psycopg.Error as error:
            if error.sqlstate not in _STALE_PREPARED or not _forget_prepared(conn, error):
                raise
            if conn.pgconn.transaction_status == pq.TransactionStatus.INERROR:
                raise
        return await run(conn)

    async def cancel_query(self, task: asyncio.Task[Any]) -> None:
        """Stop a running statement: send PostgreSQL a cancel request and
        wait for the statement to end. Unless it ends with PostgreSQL's
        ``57014``, the cancel was not confirmed and ``retire`` is set; a
        statement still running after the drain timeout closes the
        session."""
        if not self._statement_active():
            await _cancel(task)
            return
        await self._send_cancel()
        done, _ = await asyncio.wait([task], timeout=_DRAIN_TIMEOUT)
        if not done:
            self._retire = self._unconfirmed = True
            await self.close()
            await _cancel(task)
            return
        error = self._failure
        if not (isinstance(error, psycopg.Error) and error.sqlstate == _QUERY_CANCELED):
            self._retire = self._unconfirmed = True

    async def interrupt(self) -> bool:
        """Ask PostgreSQL to cancel whatever runs now; whether nothing was
        running. Until a statement ends cancelled, the cancel may still hit
        the next one."""
        idle = not self._statement_active()
        self._cancel_pending = True
        await self._send_cancel()
        return idle

    # --- streams --------------------------------------------------------------

    async def open_stream(self, sql: str, params: Sequence[object]) -> AsyncIterator[Any]:
        await self._stop_pump()
        async with self._using() as conn:
            self._busy += 1
            cursor = conn.cursor(row_factory=dict_row)
            size = _STREAM_CHUNK if pq.version() >= 170000 else 1
            return cursor.stream(_text(sql), params, size=size)

    async def next_rows(self, rows: AsyncIterator[Any]) -> list[dict[str, Any]]:
        """Up to a chunk of rows; ``[]`` at the end."""
        chunk: list[dict[str, Any]] = []
        async with self._using():
            async for row in rows:
                chunk.append(row)
                if len(chunk) >= _STREAM_CHUNK:
                    break
        return chunk

    async def close_stream(self, rows: AsyncIterator[Any]) -> None:
        """End a stream. A statement still running gets a moment to finish
        on its own; then it is cancelled as an interrupted query is
        (``cancel_query``), and drained here rather than by psycopg, whose
        own cancel says nothing of whether PostgreSQL confirmed it."""
        try:
            async with self._using():
                if self._statement_active():
                    await self._abort_stream(rows)
                aclose = getattr(rows, "aclose", None)
                if aclose is not None:
                    with contextlib.suppress(Exception):
                        await aclose()
        except psycopg.OperationalError:
            # Closing: the stream ends with the connection.
            pass
        finally:
            self._busy -= 1
            self._start_pump()

    async def _abort_stream(self, rows: AsyncIterator[Any]) -> None:
        """Drain the rest of an abandoned stream, cancelling it unless it ends
        within ``_ABORT_GRACE`` (Effect's ``drainAborted``)."""

        async def drain() -> BaseException | None:
            try:
                async with self._using():
                    async for _ in rows:
                        pass
            except Exception as error:
                return self.explain(error)
            return None

        draining = asyncio.get_running_loop().create_task(drain())
        done, _ = await asyncio.wait([draining], timeout=_ABORT_GRACE)
        if done:
            return
        await self._send_cancel()
        done, _ = await asyncio.wait([draining], timeout=_DRAIN_TIMEOUT)
        if not done:
            self._retire = self._unconfirmed = True
            await self.close()
            await _cancel(draining)
            return
        error = draining.result()
        if isinstance(error, psycopg.Error) and error.sqlstate == _QUERY_CANCELED:
            self._cancel_pending = False
        else:
            self._retire = self._unconfirmed = True

    # --- notifications --------------------------------------------------------

    def subscribe(self, channel: str, capacity: int) -> Mailbox:
        """A mailbox of ``channel``'s notifications (and of the error that
        ended the session), holding at most ``capacity``. The caller sends
        ``LISTEN`` first."""
        mailbox = Mailbox(capacity)
        self._subscribers.setdefault(channel, set()).add(mailbox)
        self._start_pump()
        return mailbox

    def unsubscribe(self, channel: str, mailbox: Mailbox) -> bool:
        """Remove a subscriber; ``True`` when it was the channel's last."""
        subscribers = self._subscribers.get(channel)
        if subscribers is None:
            return False
        subscribers.discard(mailbox)
        if subscribers:
            return False
        del self._subscribers[channel]
        return True

    def _start_pump(self) -> None:
        if self._pump is None and self._busy == 0 and self._subscribers and not self.closed:
            self._pump = asyncio.get_running_loop().create_task(self._run_pump())

    async def _stop_pump(self) -> None:
        pump, self._pump = self._pump, None
        if pump is not None:
            await _cancel(pump)

    async def _run_pump(self) -> None:
        try:
            async with self._using() as conn:
                async for notify in conn.notifies():
                    note = Notification(notify.pid, notify.channel, notify.payload)
                    for mailbox in self._subscribers.get(notify.channel, ()):
                        mailbox.deliver(note)
        except psycopg.Error as error:
            self.fail_subscribers(self.explain(error))

    def fail_subscribers(self, error: BaseException) -> None:
        for subscribers in self._subscribers.values():
            for mailbox in subscribers:
                mailbox.items.put_nowait(error)

    async def close(self) -> None:
        """Close the connection once no operation uses it. Shutting the
        socket down first ends the waiting ones with a connection error."""
        self._closing = True
        await self._stop_pump()
        others = self._operations - {asyncio.current_task()}
        if others:
            self._shut_down_socket()
            await asyncio.wait(others)
        await self._conn.close()
        self._observe()

    def _shut_down_socket(self) -> None:
        with (
            contextlib.suppress(OSError, psycopg.Error),
            socket.socket(fileno=os.dup(self._conn.fileno())) as sock,
        ):
            sock.shutdown(socket.SHUT_RDWR)


async def _cancel(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.wait([task])


class Mailbox:
    """One listener's notifications on their way from the session's loop
    to its queue. Past ``capacity`` waiting it takes no more and holds a
    ``FellBehind`` instead, so a publisher outpacing the listener cannot
    grow it without limit."""

    __slots__ = ("behind", "capacity", "items")

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self.behind = False
        self.items: asyncio.Queue[Notification | BaseException] = asyncio.Queue()

    def deliver(self, note: Notification) -> None:
        if self.behind:
            return
        if self.items.qsize() >= self.capacity:
            self.behind = True
            self.items.put_nowait(FellBehind("PgConnection.listen", self.capacity))
            return
        self.items.put_nowait(note)


async def next_notification(mailbox: Mailbox) -> list[Notification | BaseException]:
    """The notifications waiting in ``mailbox``, at least one."""
    items = mailbox.items
    first = await items.get()
    batch = [first]
    while not items.empty():
        batch.append(items.get_nowait())
    return batch


__all__ = [
    "Field",
    "Mailbox",
    "Notification",
    "Result",
    "Session",
    "next_notification",
    "parse_command_tag",
]
