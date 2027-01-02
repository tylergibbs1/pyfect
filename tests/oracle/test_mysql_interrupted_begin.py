"""Port of "releases an interrupted BEGIN safely ($outcome)", one of the titles "with a fake
mysql2 pool" of ``sql-mysql2/test/MysqlClient.integration.test.ts``, against a fake asyncmy
connection (``asyncmy.connect`` replaced), since no server leaves a ``BEGIN`` unanswered on
request."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Generator
from typing import Any

import pytest

pytest.importorskip("asyncmy")

import asyncmy
from asyncmy.errors import OperationalError

import pyfect as fx
from pyfect import testing
from pyfect.sql import mysql
from pyfect.sql.error import is_sql_error
from pyfect.sql.mysql import _session


class _Server:
    """Leaves ``unanswered`` unanswered until ``KILL QUERY`` names its connection, or for good
    when ``stalls``. Everything but ``begun`` is used on the SQL loop thread only, and read
    once the transaction has ended."""

    def __init__(self, outcome: str, unanswered: str = "BEGIN") -> None:
        self.unanswered = unanswered
        self.stalls = outcome == "BEGIN stalled"
        self.refuses_rollback = outcome == "rollback failed"
        self.log: list[str] = []
        self.connections: list[_Connection] = []
        self.begun = threading.Event()
        self._killed = asyncio.Event()

    async def connect(self, **_options: Any) -> _Connection:
        self.connections.append(_Connection(self, len(self.connections) + 1))
        return self.connections[-1]

    async def answer(self, sql: str) -> None:
        self.log.append(sql)
        if sql == self.unanswered:
            self.begun.set()
            # Answers in the end without a kill too, so a statement no interrupt reaches fails
            # the test instead of hanging it.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(3):
                    await self._killed.wait()
        elif sql.startswith("KILL QUERY") and not self.stalls:
            self._killed.set()
        elif sql == "ROLLBACK" and self.refuses_rollback:
            raise OperationalError(1317, "Query execution was interrupted")


class _Cursor:
    def __init__(self, server: _Server) -> None:
        self._server = server
        self._rows: list[Any] = []
        self.description: tuple[tuple[str], ...] | None = None
        self.rowcount = 0
        self.lastrowid = 0

    async def execute(self, sql: str) -> int:
        await self._server.answer(sql)
        if sql.startswith("SELECT"):
            self.description = (("value",),)
            # The check of a new connection reads that its autocommit is on.
            self._rows = [(1,)] if "@@SESSION" in sql else [{"value": 1}]
        return 0

    async def fetchall(self) -> list[Any]:
        return self._rows

    async def nextset(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _Connection:
    server_status = 0
    _encoding = "utf8"

    def __init__(self, server: _Server, id: int) -> None:
        self._server = server
        self._id = id
        self.connected = True

    def _write_bytes(self, data: bytes) -> None:
        return None

    def thread_id(self) -> int:
        return self._id

    def cursor(self, _cursor: type[Any]) -> _Cursor:
        return _Cursor(self._server)

    async def ensure_closed(self) -> None:
        self.close()

    def close(self) -> None:
        # Connection 1 is the pool's; the others are opened to kill something.
        if self.connected and self._id == 1:
            self._server.log.append("closed")
        self.connected = False


_CONFIG = mysql.MysqlClientConfig(max_connections=1, disable_prepared_statements=True)


@pytest.mark.parametrize(
    ("outcome", "cleanup"),
    [
        ("rolled back", ["ROLLBACK"]),
        ("rollback failed", ["ROLLBACK", "closed"]),
        ("BEGIN stalled", ["closed", "KILL 1"]),
    ],
    ids=["rolled back", "rollback failed", "BEGIN stalled"],
)
@testing.live
def test_releases_an_interrupted_begin_safely(
    monkeypatch: pytest.MonkeyPatch, outcome: str, cleanup: list[str]
):
    """with a fake mysql2 pool / releases an interrupted BEGIN safely ($outcome)

    Adapted: a connection cut short is also killed on the server, and the next statement shows
    which connection the pool kept."""
    server = _Server(outcome)
    monkeypatch.setattr(asyncmy, "connect", server.connect)
    if server.stalls:
        # How long the driver waits for a killed statement to end.
        monkeypatch.setattr(_session, "_KILL_TIMEOUT", 0.05)

    def body() -> Generator[Any, Any]:
        sql = yield from mysql.MysqlClient()
        server.log.clear()
        transaction = yield from sql.with_transaction(
            fx.sync(lambda: server.log.append("body"))
        ).fork()
        while not server.begun.is_set():
            yield from fx.sleep("10 millis")
        yield from transaction.interrupt()
        ex = yield from transaction.await_exit()

        assert server.log == ["BEGIN", "KILL QUERY 1", *cleanup]
        assert isinstance(ex, fx.Failure)
        assert ex.cause.has_interrupts
        assert ex.cause.has_interrupts_only == (outcome != "rollback failed")
        assert server.connections[0].connected == (outcome == "rolled back")
        assert (yield from sql("SELECT 1 AS value")) == [{"value": 1}]

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(mysql.layer(_CONFIG)))


@testing.live
def test_statements_after_one_that_had_to_be_cut_short_fail_as_an_ended_transaction(
    monkeypatch: pytest.MonkeyPatch,
):
    """(pyfect) Closing the connection of a statement that ignores ``KILL QUERY`` ends its
    transaction, so what follows in it fails as in Effect, without reaching a server."""
    server = _Server("BEGIN stalled", unanswered="SELECT SLEEP(60)")
    monkeypatch.setattr(asyncmy, "connect", server.connect)
    monkeypatch.setattr(_session, "_KILL_TIMEOUT", 0.05)
    outcomes: list[fx.Exit[Any, Any]] = []

    def body() -> Generator[Any, Any]:
        sql = yield from mysql.MysqlClient()
        yield from sql("SELECT SLEEP(60)").timeout("20 millis").ignore()
        outcomes.append((yield from sql("SELECT 1 AS value").exit()))
        outcomes.append((yield from sql.with_transaction(fx.void).exit()))

    def transaction() -> Generator[Any, Any]:
        sql = yield from mysql.MysqlClient()
        yield from sql.with_transaction(fx.gen(body)).ignore()

    yield from fx.scoped(fx.gen(transaction)).pipe(fx.provide(mysql.layer(_CONFIG)))
    assert len(outcomes) == 2
    for outcome in outcomes:
        assert isinstance(outcome, fx.Failure)
        error = outcome.cause.squash()
        assert is_sql_error(error)
        assert error.reason.message == "SqlClient: the transaction has already ended"
    assert "SELECT 1 AS value" not in server.log
