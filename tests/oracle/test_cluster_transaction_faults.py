"""What a ``WithTransaction`` entity request does when its transaction fails, on real databases:
its handler's writes land exactly once, and the caller gets the reply that goes with them.
And what a request does when storage is gone for longer than a reply's retries used to last.

``tests/test_cluster_transaction_recovery.py`` has Effect's own tests, over memory storage.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import os
import socket
import sqlite3
from collections.abc import Callable, Generator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import pytest
from _db_names import fresh_name

import pyfect as fx
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import runner_health, runner_storage, runners, sharding, sharding_config
from pyfect.cluster import sql_message_storage as SqlMessageStorage
from pyfect.cluster.cluster_schema import Persisted, WithTransaction
from pyfect.cluster.entity import Entity, Request
from pyfect.cluster.message_storage import MessageStorage, MessageStorageService
from pyfect.context import Reference
from pyfect.latch import Latch
from pyfect.layer import Layer
from pyfect.rpc import make as make_rpc
from pyfect.sql.client import SqlClient, SqlClientService, make_with_transaction
from pyfect.sql.connection import Connection
from pyfect.sql.error import ConnectionError, SqlError

from ._sharding_fixtures import patched
from ._sql_storage_backends import BACKENDS, Backend, make_backend
from ._sqlite import SQLITE_FILE, make_client


class Ledger(Entity, type="Ledger"):
    transfer = (
        make_rpc("transfer", success=S.String)
        .annotate(Persisted, True)
        .annotate(WithTransaction, True)
    )
    note = make_rpc("note", success=S.String).annotate(Persisted, True)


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
    """A runner whose ``transfer`` and ``note`` run ``handler``, on ``sql``'s message storage.
    ``builds`` gets an item each time the entity's handlers are built."""

    def run(_: Request[None]) -> fx.Effect[str]:
        return fx.gen(handler).or_die()

    def build():
        builds.append(None)
        return Ledger.handlers().handle(Ledger.transfer)(run).handle(Ledger.note)(run)

    def marked(storage: MessageStorageService) -> MessageStorageService:
        """Tells an entity request's transactions from the storage's own."""

        def with_transaction(effect: fx.Effect[Any, Any, Any]) -> fx.Effect[Any, Any, Any]:
            return storage.with_transaction(effect).pipe(fx.provide_service(OfRequest, True))

        return patched(storage, with_transaction=with_transaction)

    entity: Layer[Any, Any, Any] = Ledger.to_layer_effect(
        fx.sync(build),
        disable_fatal_defects=disable_fatal_defects,
        defect_retry_policy=fx.schedule.spaced("50 millis"),
    )
    storage = (
        fx.layer.effect(MessageStorage, MessageStorage().map(marked))
        .pipe(fx.layer.provide(SqlMessageStorage.layer_with(prefix=prefix)))
        .pipe(fx.layer.provide(fx.layer.succeed(SqlClient, sql)))
    )
    return (
        entity.pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide(storage))
        .pipe(fx.layer.provide(sharding_config.layer(CONFIG)))
    )


class OfRequest(Reference[bool], key="tests/cluster_transaction_faults/OfRequest"):
    """Whether the transaction being run is an entity request's."""

    @classmethod
    def default(cls) -> bool:
        return False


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


type Fault = Callable[[Connection, fx.Effect[None, SqlError]], fx.Effect[None, Any]]
type Disconnect = Callable[[Connection], fx.Effect[object, Any]]
type Stage = Literal["BEGIN", "handler", "COMMIT", "COMMIT ack"]


def disconnecting(sql: SqlClientService, other: SqlClientService) -> Disconnect:
    """Loses a connection of ``sql``: the network drops PostgreSQL's, which fails with a
    retryable error, and the server ends the others', which fail with an unknown one."""

    def drop(connection: Connection) -> None:
        from pyfect.sql.pg.client import PgSqlConnection

        assert isinstance(connection, PgSqlConnection)
        descriptor = os.dup(connection.connection._shared.session._conn.fileno())
        with socket.socket(fileno=descriptor) as shared:
            shared.shutdown(socket.SHUT_RDWR)

    def kill(connection: Connection, session: str) -> fx.Effect[object, Any]:
        rows = connection.execute_unprepared(f"SELECT {session} AS id", (), None)
        return rows.flat_map(lambda found: other.unsafe(f"KILL {found[0]['id']}").unprepared)

    match sql.dialect:
        case "pg":
            return lambda connection: fx.sync(lambda: drop(connection))
        case "mysql":
            return lambda connection: kill(connection, "CONNECTION_ID()")
        case _:
            return lambda connection: kill(connection, "@@SPID")


def failing_once(
    sql: SqlClientService, control: Literal["BEGIN", "COMMIT"], fault: Fault
) -> SqlClientService:
    """``sql``, whose ``control`` runs through ``fault`` in an entity request's first
    transaction."""
    options = sql._with_transaction._options
    failed: list[None] = []

    def first(connection: Connection, end: fx.Effect[None, SqlError]) -> fx.Effect[None, Any]:
        def run(of_request: bool) -> fx.Effect[None, Any]:
            if not of_request or failed:
                return end
            failed.append(None)
            return fault(connection, end)

        return OfRequest().flat_map(run)

    def begin(
        connection: Connection, statement: str | None, restore: fx.Restore
    ) -> fx.Effect[None, SqlError]:
        return first(connection, options.begin(connection, statement, restore))

    def commit(connection: Connection) -> fx.Effect[None, SqlError]:
        return first(connection, options.commit(connection))

    fields = sql.fields()
    fields["with_transaction"] = make_with_transaction(
        replace(options, begin=begin) if control == "BEGIN" else replace(options, commit=commit)
    )
    return SqlClientService(**fields)


def losing_connection(
    sql: SqlClientService, stage: Stage, disconnect: Disconnect
) -> SqlClientService:
    def lost(connection: Connection, end: fx.Effect[None, SqlError]) -> fx.Effect[None, Any]:
        return disconnect(connection).and_then(end)

    def unheard(connection: Connection, end: fx.Effect[None, SqlError]) -> fx.Effect[None, Any]:
        error = SqlError(reason=ConnectionError(cause="connection lost"))
        return end.and_then(disconnect(connection)).and_then(fx.fail(error))

    match stage:
        case "handler":
            return sql
        case "COMMIT ack":
            return failing_once(sql, "COMMIT", unheard)
        case _:
            return failing_once(sql, stage, lost)


@pytest.fixture
def deferring(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    """A database that checks deferred constraints at COMMIT."""
    return make_backend(request, tmp_path)


@pytest.fixture(params=["pg", "mysql", "mssql"])
def remote(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    """The databases reached over a connection that can be lost."""
    return make_backend(request, tmp_path)


@pytest.mark.parametrize(
    ("stage", "disable_fatal_defects", "attempts"),
    [("BEGIN", False, 1), ("handler", True, 2), ("COMMIT", True, 2), ("COMMIT ack", True, 1)],
)
@testing.live
def test_a_transaction_that_loses_its_connection_applies_its_writes_once(
    remote: Backend, stage: Stage, disable_fatal_defects: bool, attempts: int
):
    """Effect-TS/effect#11708: only a transaction that did not commit runs its handler again."""
    runs: list[None] = []
    builds: list[None] = []

    @fx.gen
    def body():
        client = yield from remote.client()
        disconnect = disconnecting(client, (yield from remote.client()))
        sql = losing_connection(client, stage, disconnect)
        accounts = Accounts(sql, fresh_name("accounts"))
        yield from accounts.create()

        def transfer():
            runs.append(None)
            yield from accounts.add(1, -1)
            if stage == "handler" and len(runs) == 1:
                yield from disconnect((yield from sql.transaction_service()).connection)
            yield from accounts.add(2, 1)
            return "moved"

        layer = ledger_layer(
            sql, remote.prefix, transfer, builds, disable_fatal_defects=disable_fatal_defects
        )

        @fx.gen
        def call():
            return (yield from (yield from Ledger.client())("1").transfer())

        assert (yield from call.pipe(fx.provide(layer))) == "moved"
        assert len(runs) == attempts
        assert len(builds) == 1 or not disable_fatal_defects
        assert (yield from accounts.totals()) == [-1, 1]

    yield from fx.scoped(body)


@pytest.mark.parametrize("deferring", ["pg"], indirect=True)
@testing.live
def test_a_constraint_that_fails_the_commit_is_the_reply(deferring: Backend):
    """It fails every run, so running the request again would never answer its caller."""
    runs: list[None] = []

    @fx.gen
    def body():
        sql = yield from deferring.client()
        table = sql.identifier(fresh_name("once"))
        yield from sql("CREATE TABLE {} (k INT UNIQUE DEFERRABLE INITIALLY DEFERRED)", table)

        def transfer():
            runs.append(None)
            yield from sql("INSERT INTO {} VALUES (1), (1)", table)
            return "moved"

        layer = ledger_layer(sql, deferring.prefix, transfer, [], disable_fatal_defects=True)

        @fx.gen
        def call():
            return (yield from (yield from Ledger.client())("1").transfer().exit())

        exit = yield from call.pipe(fx.provide(layer))
        assert isinstance(exit, Exit.Failure)
        assert "duplicate key" in str(exit.cause)
        assert len(runs) == 1
        assert (yield from sql("SELECT k FROM {}", table)) == []

    yield from fx.scoped(body)


@pytest.mark.parametrize(
    ("control", "disable_fatal_defects", "attempts"), [("BEGIN", False, 1), ("COMMIT", True, 2)]
)
@testing.live
def test_a_transaction_that_finds_the_sqlite_file_locked_applies_its_writes_once(
    tmp_path: Path, control: Literal["BEGIN", "COMMIT"], disable_fatal_defects: bool, attempts: int
):
    """Effect-TS/effect#11708, on SQLite. Another process writing makes BEGIN fail, and one
    reading makes COMMIT fail while the file has a rollback journal."""
    runs: list[None] = []
    builds: list[None] = []

    @fx.gen
    def body():
        client = yield from make_client(tmp_path, disable_wal=True, busy_timeout=0)
        rival = sqlite3.connect(
            tmp_path / SQLITE_FILE, isolation_level=None, check_same_thread=False
        )
        yield from fx.add_finalizer(lambda _: fx.sync(rival.close))

        def lock() -> None:
            rival.execute("BEGIN IMMEDIATE" if control == "BEGIN" else "BEGIN")
            rival.execute("SELECT count(*) FROM sqlite_master").fetchall()

        def locked(_: Connection, end: fx.Effect[None, SqlError]) -> fx.Effect[None, Any]:
            unlock = fx.sync(lambda: rival.execute("ROLLBACK"))
            return fx.sync(lock).and_then(end).on_exit(lambda _: unlock)

        sql = failing_once(client, control, locked)
        accounts = Accounts(sql, "accounts")
        yield from accounts.create()

        def transfer():
            runs.append(None)
            yield from accounts.add(1, -1)
            yield from accounts.add(2, 1)
            return "moved"

        layer = ledger_layer(
            sql, "cluster", transfer, builds, disable_fatal_defects=disable_fatal_defects
        )

        @fx.gen
        def call():
            return (yield from (yield from Ledger.client())("1").transfer())

        assert (yield from call.pipe(fx.provide(layer))) == "moved"
        assert (len(runs), len(builds)) == (attempts, 1)
        assert (yield from accounts.totals()) == [-1, 1]

    yield from fx.scoped(body)


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    return make_backend(request, tmp_path)


def rename(sql: SqlClientService, table: str, to: str) -> fx.Effect[object, Any]:
    if sql.dialect == "mssql":
        return sql("EXEC sp_rename {}, {}", table, to)
    return sql("ALTER TABLE {} RENAME TO {}", sql.identifier(table), sql.identifier(to))


@testing.live
def test_a_reply_outlasts_a_storage_outage(backend: Backend):
    """Effect-TS/effect#11708: the replies table is gone as the handler ends, for
    longer than the four tries 200 ms apart that a reply used to get."""
    runs: list[None] = []
    replies = f"{backend.prefix}_replies"

    @fx.gen
    def body():
        sql = yield from backend.client()

        def note():
            runs.append(None)
            yield from rename(sql, replies, f"{replies}_away")
            back = rename(sql, f"{replies}_away", replies)
            yield from back.delay("1200 millis").fork_daemon()
            return "noted"

        layer = ledger_layer(sql, backend.prefix, note, [], disable_fatal_defects=False)

        @fx.gen
        def call():
            return (yield from (yield from Ledger.client())("1").note())

        assert (yield from call.pipe(fx.provide(layer))) == "noted"
        assert len(runs) == 1

    yield from fx.scoped(body)
