"""(pyfect) Which migrations a run picks around id 0, on every database the migrator supports
(Effect #10834; its own test is SQLite's, ported in ``test_sqlite_migrator.py``).

With nothing recorded every migration runs, id 0 too. Otherwise only those newer than the
latest recorded one run, so a database past id 0 never runs it, as in Effect
(``Migrator.ts``: ``Option.isSome(latest) && currentId <= latest.value.id``). D1 has no
transactions, so the migrator doesn't run there. The server cases skip without Docker (or,
for PostgreSQL, a server).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from _db_names import fresh_name

import pyfect as fx
from pyfect import redacted, testing
from pyfect.sql import SqlClient, migrator
from pyfect.sql.migrator import Runner


@dataclass(frozen=True)
class Database:
    layer: fx.Layer[Any, Any, Any]
    run: Runner[Any]


def _sqlite(_request: pytest.FixtureRequest, tmp_path: Path) -> Database:
    from pyfect.sql import sqlite

    config = sqlite.SqliteClientConfig(filename=str(tmp_path / "test.db"))
    return Database(sqlite.layer(config), migrator.make())


def _libsql(request: pytest.FixtureRequest, _tmp_path: Path) -> Database:
    from pyfect.sql import libsql

    server = request.getfixturevalue("libsql_server")
    return Database(libsql.layer(libsql.LibsqlClientConfig(url=server.url)), migrator.make())


def _pg(request: pytest.FixtureRequest, _tmp_path: Path) -> Database:
    pytest.importorskip("psycopg")
    from pyfect.sql import pg

    server = request.getfixturevalue("pg_server")
    return Database(pg.layer(pg.PgPoolConfig(url=server.url)), migrator.make())


def _mysql(request: pytest.FixtureRequest, _tmp_path: Path) -> Database:
    pytest.importorskip("asyncmy")
    from pyfect.sql import mysql

    server = request.getfixturevalue("mysql_server")
    return Database(mysql.layer(mysql.MysqlClientConfig(url=server.url)), migrator.make())


def _mssql(request: pytest.FixtureRequest, _tmp_path: Path) -> Database:
    pytest.importorskip("pytds")
    from pyfect.sql import mssql

    server = request.getfixturevalue("mssql_server")
    return Database(mssql.layer(server.config()), migrator.make())


def _clickhouse(request: pytest.FixtureRequest, _tmp_path: Path) -> Database:
    from pyfect.sql import clickhouse
    from pyfect.sql.clickhouse import migrator as clickhouse_migrator

    from ._clickhouse import PASSWORD, USER

    server = request.getfixturevalue("clickhouse_server")
    config = clickhouse.ClickhouseClientConfig(
        url=server.url, username=USER, password=redacted.make(PASSWORD)
    )
    return Database(clickhouse.layer(config), clickhouse_migrator.run)


DATABASES: dict[str, Callable[[pytest.FixtureRequest, Path], Database]] = {
    "sqlite": _sqlite,
    "libsql": _libsql,
    "pg": _pg,
    "mysql": _mysql,
    "mssql": _mssql,
    "clickhouse": _clickhouse,
}


@pytest.fixture(params=list(DATABASES))
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Database:
    """A client layer on the database, its server started before the test's timeout runs, and
    its migration runner."""
    return DATABASES[request.param](request, tmp_path)


@testing.live
@pytest.mark.parametrize(
    ("before", "expected"),
    [
        pytest.param([], [0, 1, 2], id="nothing-recorded"),
        pytest.param([0], [1, 2], id="latest-is-0"),
        pytest.param([1], [2], id="past-0-without-running-it"),
    ],
)
def test_a_run_picks_every_migration_or_those_after_the_latest_recorded(
    database: Database, before: list[int], expected: list[int]
):
    """(pyfect) a run picks every migration when none is recorded, else those after the latest"""
    table = fresh_name("id_zero")
    ran: list[int] = []

    def run(ids: list[int]):
        loader = migrator.from_record(
            {f"{id_:04}_m{id_}": fx.sync(lambda id_=id_: ran.append(id_)) for id_ in ids}
        )
        return database.run(loader=loader, table=table)

    def recorded():
        sql = yield from SqlClient()
        rows = yield from sql(
            "SELECT migration_id FROM {} ORDER BY migration_id", sql.identifier(table)
        )
        return [row["migration_id"] for row in rows]

    def body():
        yield from run(before)
        assert (yield from fx.gen(recorded)) == before
        ran.clear()

        assert (yield from run([0, 1, 2])) == [(id_, f"m{id_}") for id_ in expected]
        assert ran == expected
        assert (yield from fx.gen(recorded)) == before + expected

        assert (yield from run([0, 1, 2])) == []
        assert ran == expected

    yield from fx.gen(body).pipe(fx.provide(database.layer)).pipe(fx.provide(fx.platform.layer))
