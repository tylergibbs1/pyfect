"""What a ``WithTransaction`` entity request does when its transaction fails, on real databases:
its handler's writes land exactly once, and the caller gets the reply that goes with them.

``tests/test_cluster_transaction_recovery.py`` has Effect's own tests, over memory storage.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from _db_names import fresh_name

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import runner_health, runner_storage, runners, sharding, sharding_config
from pyfect.cluster import sql_message_storage as SqlMessageStorage
from pyfect.cluster.cluster_schema import Persisted, WithTransaction
from pyfect.cluster.entity import Entity, Request
from pyfect.latch import Latch
from pyfect.layer import Layer
from pyfect.rpc import make as make_rpc
from pyfect.sql.client import SqlClient, SqlClientService

from ._sql_storage_backends import Backend, make_backend


class Ledger(Entity, type="Ledger"):
    transfer = (
        make_rpc("transfer", success=S.String)
        .annotate(Persisted, True)
        .annotate(WithTransaction, True)
    )


CONFIG = replace(
    sharding_config.DEFAULTS,
    shards_per_group=1,
    entity_message_poll_interval=fx.duration.millis(100),
    entity_termination_timeout=fx.duration.millis(0),
)

type Handler = Callable[[], Generator[fx.Effect[Any, Any, Any], Any, str]]


def ledger_layer(
    sql: SqlClientService,
    prefix: str,
    handler: Handler,
    builds: list[None],
    *,
    disable_fatal_defects: bool,
) -> Layer[Any, Any, Any]:
    """A runner whose ``transfer`` runs ``handler``, on ``sql``'s message storage. ``builds``
    gets an item each time the entity's handlers are built."""

    def transfer(_: Request[None]) -> fx.Effect[str]:
        return fx.gen(handler).or_die()

    def build():
        builds.append(None)
        return Ledger.handlers().handle(Ledger.transfer)(transfer)

    entity: Layer[Any, Any, Any] = Ledger.to_layer_effect(
        fx.sync(build),
        disable_fatal_defects=disable_fatal_defects,
        defect_retry_policy=fx.schedule.spaced("50 millis"),
    )
    storage = SqlMessageStorage.layer_with(prefix=prefix).pipe(
        fx.layer.provide(fx.layer.succeed(SqlClient, sql))
    )
    return (
        entity.pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide(storage))
        .pipe(fx.layer.provide(sharding_config.layer(CONFIG)))
    )


@dataclass(frozen=True)
class Accounts:
    """Two accounts, 1 and 2, whose ``n`` sums what was added to them. The key is a number: SQL
    Server scans, and so locks, every row to compare a ``CHAR`` key with the text sent."""

    sql: SqlClientService
    table: str

    def create(self) -> fx.Effect[Any, Any]:
        sql, table = self.sql, self.sql.identifier(self.table)
        created = sql("CREATE TABLE {} (k INT PRIMARY KEY, n INT NOT NULL)", table)
        rows = [{"k": 1, "n": 0}, {"k": 2, "n": 0}]
        return created.and_then(sql("INSERT INTO {} {}", table, sql.insert(rows)))

    def add(self, key: int, n: int) -> fx.Effect[Any, Any]:
        table = self.sql.identifier(self.table)
        return self.sql("UPDATE {} SET n = n + {} WHERE k = {}", table, n, key)

    def totals(self) -> fx.Effect[list[object], Any]:
        table = self.sql.identifier(self.table)
        rows = self.sql("SELECT n FROM {} WHERE k <= 2 ORDER BY k", table)
        return rows.map(lambda found: [row["n"] for row in found])


def lose_deadlocks(sql: SqlClientService) -> fx.Effect[Any, Any]:
    """Makes the open transaction the one the database ends when it is in a deadlock."""
    match sql.dialect:
        case "pg":
            return sql("SET LOCAL deadlock_timeout = '10ms'")
        case "mssql":
            return sql("SET DEADLOCK_PRIORITY LOW")
        case _:
            return fx.void  # MySQL ends the one that changed fewer rows


def win_deadlocks(sql: SqlClientService, accounts: Accounts) -> fx.Effect[Any, Any]:
    if sql.dialect == "pg":
        return sql("SET LOCAL deadlock_timeout = '30s'")
    weight = [{"k": key, "n": 0} for key in range(3, 11)]
    return sql("INSERT INTO {} {}", sql.identifier(accounts.table), sql.insert(weight))


@pytest.fixture(params=["pg", "mysql", "mssql"])
def locking(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    """The databases whose transactions can deadlock."""
    return make_backend(request, tmp_path)


@testing.live(timeout="30 seconds")
def test_a_handler_the_database_ends_in_a_deadlock_runs_again(locking: Backend):
    """Effect-TS/effect#11691: the deadlock is not the request's reply, and only the second
    run's writes are kept."""
    held, blocked = Latch(), Latch()
    runs: list[None] = []
    builds: list[None] = []

    @fx.gen
    def body():
        sql = yield from locking.client()
        rival_sql = yield from locking.client()
        accounts = Accounts(sql, fresh_name("accounts"))
        yield from accounts.create()

        def transfer():
            runs.append(None)
            yield from lose_deadlocks(sql)
            yield from accounts.add(1, 1)
            if len(runs) == 1:
                yield from held.open()
                yield from blocked.wait()
            yield from accounts.add(2, 1)
            return "moved"

        rival = replace(accounts, sql=rival_sql)

        @fx.gen
        def rival_transfer():
            yield from held.wait()
            yield from win_deadlocks(rival_sql, accounts)
            yield from rival.add(2, 10)
            yield from blocked.open()
            yield from rival.add(1, 10)

        rivalry = yield from rival_sql.with_transaction(rival_transfer).fork()
        layer = ledger_layer(sql, locking.prefix, transfer, builds, disable_fatal_defects=True)

        @fx.gen
        def call():
            return (yield from (yield from Ledger.client())("1").transfer())

        assert (yield from call.pipe(fx.provide(layer))) == "moved"
        yield from rivalry.join()
        assert (len(runs), len(builds)) == (2, 1)
        assert (yield from accounts.totals()) == [11, 11]

    yield from fx.scoped(body)
