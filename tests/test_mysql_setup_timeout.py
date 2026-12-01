"""(pyfect) A MySQL server that stops answering after login can't hold up the pool.

A pool opens its connections in fibers of its own, which interrupting a waiting statement does
not stop, so the steps that confirm a new connection's autocommit have a limit of their own.
Against a fake asyncmy connection, whose second connection never answers one of those steps."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("asyncmy")

import asyncmy

import pyfect as fx
from pyfect import testing
from pyfect.sql import mysql
from pyfect.sql.error import ConnectionError, SqlError
from pyfect.sql.mysql import _asyncmy


class _Cursor:
    description = (("n",),)

    def __init__(self, conn: _Connection) -> None:
        self._conn = conn
        self._rows: list[Any] = []

    async def execute(self, query: str) -> int:
        is_check = "@@SESSION.autocommit" in query
        await self._conn.answer("check" if is_check else query)
        self._rows = [(int(self._conn.autocommit),)] if is_check else [{"n": 1}]
        return 1

    async def fetchall(self) -> list[Any]:
        return self._rows

    async def nextset(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _Connection:
    """A session that starts with autocommit off and never answers its ``stalls_at``-th step."""

    server_status = 0
    _encoding = "utf8"

    def __init__(self, stalls_at: int | None) -> None:
        self.connected = True
        self.autocommit = False
        self._stalls_at = stalls_at
        self._steps = 0

    def _write_bytes(self, data: bytes) -> None:
        return None

    async def answer(self, _command: str) -> None:
        self._steps += 1
        if self._steps == self._stalls_at:
            await asyncio.get_running_loop().create_future()

    def thread_id(self) -> int:
        return 1

    def cursor(self, _cursor: type[Any]) -> _Cursor:
        return _Cursor(self)

    async def query(self, sql: str) -> int:
        await self.answer(sql)
        self.autocommit = sql.endswith("= 1")
        return 0

    async def ensure_closed(self) -> None:
        self.close()

    def close(self) -> None:
        self.connected = False


@pytest.mark.parametrize("stalls_at", [1, 2, 3], ids=["check", "set", "read_back"])
@testing.live
def test_a_connection_that_stalls_while_it_is_confirmed_leaves_the_pool_usable(
    monkeypatch: pytest.MonkeyPatch, stalls_at: int
):
    connections: list[_Connection] = []

    async def connect(**_options: Any) -> _Connection:
        connections.append(_Connection(stalls_at if len(connections) == 1 else None))
        return connections[-1]

    monkeypatch.setattr(asyncmy, "connect", connect)
    monkeypatch.setattr(_asyncmy, "CONFIRM_TIMEOUT", 0.05)

    def body():
        sql = yield from mysql.MysqlClient()
        yield from sql.reserve  # the first connection, so a statement opens the second
        error = yield from sql("SELECT 1").flip().timeout("2 seconds")
        assert isinstance(error, SqlError)
        assert isinstance(error.reason, ConnectionError)
        assert not connections[1].connected
        assert (yield from sql("SELECT 1").timeout("2 seconds")) == [{"n": 1}]
        assert len(connections) == 3

    config = mysql.MysqlClientConfig(max_connections=2, disable_prepared_statements=True)
    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(mysql.layer(config)))
