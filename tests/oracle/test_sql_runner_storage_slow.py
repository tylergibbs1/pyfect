"""Shard locks on PostgreSQL and MySQL servers while the database is slow or a table is gone
(Effect-TS/effect#11756; skips without a server). Ports of the new tests of platform-node's
``SqlRunnerStorage.integration.test.ts`` that need a server; their docstrings are the Effect
test titles. ``tests/test_cluster_slow_lock_storage.py`` has the others."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import pytest
from _db_names import fresh_name

import pyfect as fx
from pyfect import reactivity, testing
from pyfect.cluster import runner_address, shard_id, sharding_config, sql_runner_storage
from pyfect.cluster._shard_lock import LockCheck
from pyfect.cluster.runner import Runner
from pyfect.cluster.runner_storage import RunnerStorageService
from pyfect.exit import Failure
from pyfect.sql.client import SqlClient, SqlClientService
from pyfect.sql.connection import Connection

ADDRESS1 = runner_address.make("localhost", 1234)
ADDRESS2 = runner_address.make("localhost", 1235)
RUNNER = Runner(address=ADDRESS1, groups=("default",), weight=1)
SHARD = shard_id.make("default", 1)

type ClientMaker = Callable[[], fx.Effect[SqlClientService, Any, fx.Scope]]


@pytest.fixture(params=["pg", "mysql"])
def client(request: pytest.FixtureRequest) -> ClientMaker:
    if request.param == "mysql":
        pytest.importorskip("asyncmy")
        from pyfect.sql import mysql

        my_config = mysql.MysqlClientConfig(url=request.getfixturevalue("mysql_server").url)
        return lambda: mysql.make(my_config).pipe(fx.provide(reactivity.layer))
    pytest.importorskip("psycopg")
    from pyfect.sql import pg

    pg_config = pg.PgPoolConfig(url=request.getfixturevalue("pg_server").url)
    return lambda: pg.make(pg_config).pipe(fx.provide(reactivity.layer))


def make_storage(
    sql: SqlClientService, prefix: str, **config: Any
) -> fx.Effect[RunnerStorageService, Any, fx.Scope]:
    settings = sharding_config.layer(replace(sharding_config.DEFAULTS, **config))
    return (
        sql_runner_storage.make(prefix=prefix)
        .pipe(fx.provide_service(SqlClient, sql))
        .pipe(fx.provide(settings))
    )


@testing.live
def test_releases_a_shard_lock_that_a_heartbeating_runner_does_not_refresh(client: ClientMaker):
    """releases a shard lock that a heartbeating runner does not refresh"""
    sql = yield from client()
    prefix = fresh_name("unrefreshed")
    expiration = fx.duration.seconds(1)
    storage1 = yield from make_storage(sql, prefix, shard_lock_expiration=expiration)
    storage2 = yield from make_storage(sql, prefix, shard_lock_expiration=expiration)

    yield from storage1.register(RUNNER, True)
    # Sharding never learns of this lock, and the shard moves to another runner, so the runner
    # refreshes no shards.
    assert (yield from storage1.acquire(ADDRESS1, [SHARD])) == [SHARD]
    heartbeats = storage1.refresh(ADDRESS1, []).repeat(fx.schedule.spaced("200 millis"))
    yield from heartbeats.fork_scoped()

    while not (yield from storage2.acquire(ADDRESS2, [SHARD])):
        yield from fx.sleep("50 millis")
    assert (yield from storage1.get_runners) == [(RUNNER, True)]


@dataclass(eq=False)
class LockConnections:
    """The lock connections reserved from a client."""

    count: int = 0
    statements: int = 0

    def observed(self, sql: SqlClientService) -> SqlClientService:
        def reserved(connection: Connection) -> Connection:
            self.count += 1
            return _Observed(connection, self)

        fields = sql.fields()
        fields["reserve"] = sql.reserve.map(reserved)
        return SqlClientService(**fields)


class _Observed:
    def __init__(self, inner: Connection, seen: LockConnections) -> None:
        self._inner = inner
        self._seen = seen

    def _count(self, effect: fx.Effect[Any, Any]) -> fx.Effect[Any, Any]:
        def run() -> fx.Effect[Any, Any]:
            self._seen.statements += 1
            return effect

        return fx.suspend(run)

    def execute(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._count(self._inner.execute(sql, params, transform))

    def execute_raw(self, sql: str, params: Any, /) -> Any:
        return self._count(self._inner.execute_raw(sql, params))

    def execute_stream(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._inner.execute_stream(sql, params, transform)

    def execute_values(self, sql: str, params: Any, /) -> Any:
        return self._count(self._inner.execute_values(sql, params))

    def execute_values_unprepared(self, sql: str, params: Any, /) -> Any:
        return self._count(self._inner.execute_values_unprepared(sql, params))

    def execute_unprepared(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._count(self._inner.execute_unprepared(sql, params, transform))


@testing.live
def test_after_a_pooled_heartbeat_fails_an_empty_refresh_uses_the_lock_connection(
    client: ClientMaker,
):
    """after a pooled heartbeat fails, an empty refresh waits for the reserved connection"""
    seen = LockConnections()
    sql = seen.observed((yield from client()))
    prefix = fresh_name("pooled")
    storage = yield from make_storage(sql, prefix)
    runners, moved = sql.identifier(f"{prefix}_runners"), sql.identifier(f"{prefix}_moved")

    def check() -> fx.Effect[Any, Any]:
        return storage.refresh(ADDRESS1, [SHARD]).pipe(fx.provide_service(LockCheck, True))

    yield from storage.register(RUNNER, True)
    assert (yield from storage.acquire(ADDRESS1, [SHARD])) == [SHARD]
    statements = seen.statements
    # A runner without shards leaves its lock connection idle.
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert (seen.count, seen.statements) == (1, statements)

    yield from sql("ALTER TABLE {} RENAME TO {}", runners, moved)
    failed = yield from storage.refresh(ADDRESS1, []).exit()
    assert isinstance(failed, Failure)
    yield from sql("ALTER TABLE {} RENAME TO {}", moved, runners)
    # The pool's failure leaves the lock session and its locks alone, and a check of them
    # writes no heartbeat.
    assert (yield from check()) == [SHARD]
    assert (seen.count, seen.statements) == (1, statements + 1)

    # With the pool back, the liveness probe still has to reach the lock connection, once.
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert seen.statements > statements + 1
    statements = seen.statements
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert (seen.count, seen.statements) == (1, statements)


@testing.live
def test_reply_checks_share_queries_on_a_table_of_locks(client: ClientMaker):
    """Effect-TS/effect#11756, with ``shard_lock_disable_advisory``: checks made together
    confirm each shard's lease, and only those held."""
    seen = LockConnections()
    sql = seen.observed((yield from client()))
    storage = yield from make_storage(sql, fresh_name("leases"), shard_lock_disable_advisory=True)
    held = [shard_id.make("default", n) for n in range(1, 9)]
    assert set((yield from storage.acquire(ADDRESS1, held))) == set(held)
    statements = seen.statements

    def confirm(checked: shard_id.ShardId) -> fx.Effect[bool, Any]:
        refreshed = storage.refresh(ADDRESS1, [checked])
        return refreshed.pipe(fx.provide_service(LockCheck, True)).map(lambda s: s == [checked])

    checked = [*held, shard_id.make("default", 9)]
    confirmed = yield from fx.for_each(checked, confirm, concurrency="unbounded")
    assert confirmed == [*(True for _ in held), False]
    assert seen.statements == statements + 2
