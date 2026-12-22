"""Shard locks on PostgreSQL and MySQL servers while the database is slow or a table is gone
(Effect-TS/effect#11756; skips without a server). Ports of the new tests of platform-node's
``SqlRunnerStorage.integration.test.ts`` that need a server; their docstrings are the Effect
test titles. ``tests/test_cluster_slow_lock_storage.py`` has the others."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.cluster import runner_address, shard_id, sharding_config, sql_runner_storage
from pyfect.cluster._shard_lock import LockCheck
from pyfect.cluster.runner import Runner
from pyfect.cluster.runner_storage import RunnerStorageService
from pyfect.exit import Failure
from pyfect.sql.client import SqlClient, SqlClientService

from ._lock_connections import LockConnections
from ._sql_storage_backends import BACKENDS, Backend, make_backend

ADDRESS1 = runner_address.make("localhost", 1234)
ADDRESS2 = runner_address.make("localhost", 1235)
RUNNER = Runner(address=ADDRESS1, groups=("default",), weight=1)
SHARD = shard_id.make("default", 1)


@pytest.fixture(params=["pg", "mysql"])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    """The databases on which a runner reserves a lock connection."""
    return make_backend(request, tmp_path)


@pytest.fixture(params=BACKENDS)
def any_backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    return make_backend(request, tmp_path)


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
def test_releases_a_shard_lock_that_a_heartbeating_runner_does_not_refresh(backend: Backend):
    """releases a shard lock that a heartbeating runner does not refresh"""
    sql = yield from backend.client()
    prefix = backend.prefix
    # MySQL keeps heartbeats in whole seconds, so with 1 second a live runner can look expired.
    expiration = fx.duration.seconds(2)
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


@testing.live
def test_after_a_pooled_heartbeat_fails_an_empty_refresh_uses_the_lock_connection(
    backend: Backend,
):
    """after a pooled heartbeat fails, an empty refresh waits for the reserved connection"""
    seen = LockConnections()
    sql = seen.observed((yield from backend.client()))
    prefix = backend.prefix
    storage = yield from make_storage(sql, prefix)
    runners, moved = sql.identifier(f"{prefix}_runners"), sql.identifier(f"{prefix}_moved")

    def check() -> fx.Effect[Any, Any]:
        return storage.refresh(ADDRESS1, [SHARD]).pipe(fx.provide_service(LockCheck, True))

    yield from storage.register(RUNNER, True)
    assert (yield from storage.acquire(ADDRESS1, [SHARD])) == [SHARD]
    statements = len(seen.statements)
    # A runner without shards leaves its lock connection idle.
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert (seen.count, len(seen.statements)) == (1, statements)

    yield from sql("ALTER TABLE {} RENAME TO {}", runners, moved)
    failed = yield from storage.refresh(ADDRESS1, []).exit()
    assert isinstance(failed, Failure)
    yield from sql("ALTER TABLE {} RENAME TO {}", moved, runners)
    # The pool's failure leaves the lock session and its locks alone, and a check of them
    # writes no heartbeat.
    assert (yield from check()) == [SHARD]
    assert (seen.count, len(seen.statements)) == (1, statements + 1)

    # With the pool back, the liveness probe still has to reach the lock connection, once.
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert len(seen.statements) > statements + 1
    statements = len(seen.statements)
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert (seen.count, len(seen.statements)) == (1, statements)


@testing.live
def test_reply_checks_share_queries_on_a_table_of_locks(backend: Backend):
    """Effect-TS/effect#11756, with ``shard_lock_disable_advisory``: checks made together
    confirm each shard's lease, and only those held."""
    seen = LockConnections()
    sql = seen.observed((yield from backend.client()))
    storage = yield from make_storage(sql, backend.prefix, shard_lock_disable_advisory=True)
    held = [shard_id.make("default", n) for n in range(1, 9)]
    assert set((yield from storage.acquire(ADDRESS1, held))) == set(held)
    statements = len(seen.statements)

    def confirm(checked: shard_id.ShardId) -> fx.Effect[bool, Any]:
        refreshed = storage.refresh(ADDRESS1, [checked])
        return refreshed.pipe(fx.provide_service(LockCheck, True)).map(lambda s: s == [checked])

    checked = [*held, shard_id.make("default", 9)]
    yield from seen.sending.close()
    checks = fx.for_each(checked, confirm, concurrency="unbounded")
    confirming = yield from checks.fork(start_immediately=True)
    # Every check is made: one is sending its query, the others wait to share the next.
    assert len(seen.statements) == statements + 1
    yield from seen.sending.open()
    assert (yield from confirming.join()) == [*(True for _ in held), False]
    assert len(seen.statements) == statements + 2


@testing.live
def test_an_empty_refresh_succeeds_again_on_a_table_of_locks(any_backend: Backend):
    """pyfect: the probe that says lock storage has recovered refreshes no shard, which no
    database may refuse, and leaves the leases alone."""
    sql = yield from any_backend.client()
    prefix = any_backend.prefix
    storage = yield from make_storage(sql, prefix, shard_lock_disable_advisory=True)
    runners, moved = f"{prefix}_runners", f"{prefix}_moved"

    def rename(old: str, new: str) -> fx.Effect[Any, Any]:
        if sql.dialect == "mssql":
            return sql.unsafe(f"EXEC sp_rename '{old}', '{new}'")
        return sql("ALTER TABLE {} RENAME TO {}", sql.identifier(old), sql.identifier(new))

    yield from storage.register(RUNNER, True)
    assert (yield from storage.acquire(ADDRESS1, [SHARD])) == [SHARD]
    yield from rename(runners, moved)
    assert isinstance((yield from storage.refresh(ADDRESS1, []).exit()), Failure)
    yield from rename(moved, runners)
    assert (yield from storage.refresh(ADDRESS1, [])) == []
    assert (yield from storage.refresh(ADDRESS1, [SHARD])) == [SHARD]
