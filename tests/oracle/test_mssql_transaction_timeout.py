"""(pyfect) ``request_timeout`` on the requests that control a transaction, on a real SQL Server.

A cancel does not roll back an open transaction, and a request that timed out may or may not have
run. ``_mssql_proxy`` makes each case happen: it holds one request, or the answer to it, until the
client's cancel arrives.
"""

# pyright: reportPrivateUsage=false

import contextlib
from collections.abc import Callable, Generator
from typing import Any

import pytest

pytest.importorskip("pytds")

from _db_names import fresh_name

import pyfect as fx
from pyfect import testing
from pyfect.duration import millis
from pyfect.sql import mssql
from pyfect.sql.error import SqlError
from pyfect.sql.mssql._tds import RequestTimeout, TdsConnection, TransactionLost

from ._mssql import MssqlServer, query_now
from ._mssql_proxy import Held, Operation, Proxy, proxied

type Body = Callable[[mssql.MssqlClientService, Proxy, str], Generator[Any, Any, Any]]

_HELD: list[Held] = ["reply", "request"]


_LIMIT = millis(100)


@contextlib.contextmanager
def _only_unanswered_time_out(proxy: Proxy) -> Generator[None]:
    """``request_timeout`` is every request's limit, and on a loaded runner one the proxy let
    through took over 1 s (flakes-nightly, 2026-12-28): those get the limit again."""
    time_out = TdsConnection._time_out

    def time_out_unanswered(connection: TdsConnection) -> None:
        if proxy.unanswered.is_set():
            time_out(connection)
        else:
            connection._transport.set_alarm(_LIMIT.to_seconds())

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(TdsConnection, "_time_out", time_out_unanswered)
        yield


def _proxied(server: MssqlServer, body: Body) -> fx.Effect[Any, Any]:
    """``body(client, proxy, table)`` on a client with one connection."""
    table = fresh_name("timed")
    query_now(f"CREATE TABLE {table} (id INT)")

    def run(proxy: Proxy) -> fx.Effect[Any, Any]:
        def on_client():
            client = yield from mssql.MssqlClient()
            yield from body(client, proxy, table)

        # With ``encrypt=False`` the proxy can read the requests.
        config = server.config(
            port=proxy.port, encrypt=False, max_connections=1, request_timeout=_LIMIT
        )
        return fx.scoped(fx.gen(on_client)).pipe(fx.provide(mssql.layer(config)))

    def acquire_and_run():
        with proxied(server.host, server.port) as proxy, _only_unanswered_time_out(proxy):
            yield from run(proxy)

    return fx.gen(acquire_and_run)


def _insert(client: mssql.MssqlClientService, table: str, id_: int) -> fx.Effect[Any, SqlError]:
    return client("INSERT INTO {} VALUES ({})", client.identifier(table), id_)


_CONNECTION = """
SELECT connection_id AS id, @@TRANCOUNT AS open_transactions
FROM sys.dm_exec_connections WHERE session_id = @@SPID
"""
"""SQL Server reuses a closed session's ``@@SPID``, but not its ``connection_id``."""


def _timed_out(error: object, operation: str) -> bool:
    return (
        isinstance(error, SqlError)
        and error.reason.operation == operation
        and isinstance(error.reason.cause, RequestTimeout)
    )


def _replaced(
    client: mssql.MssqlClientService, table: str, before: object
) -> Generator[Any, Any, list[int]]:
    """Check the next borrower's connection is new, outside any transaction, and commits its
    write: the rows committed, as another connection sees them."""
    [now] = yield from client(_CONNECTION)
    assert now["id"] != before
    assert now["open_transactions"] == 0
    yield from _insert(client, table, 99)
    rows = query_now(f"SELECT id FROM {table} WITH (READPAST) ORDER BY id")
    return [row[0] for row in rows]


@testing.live
@pytest.mark.parametrize("held", _HELD)
def test_a_begin_that_times_out_closes_its_connection(mssql_server: MssqlServer, held: Held):
    """(pyfect) a BEGIN that times out may have opened a transaction: the next borrower is
    not in it"""

    def body(client: mssql.MssqlClientService, proxy: Proxy, table: str):
        [before] = yield from client(_CONNECTION)
        proxy.hold("begin", held)
        error = yield from client.with_transaction(_insert(client, table, 1)).flip()
        assert _timed_out(error, "beginTransaction")
        assert (yield from _replaced(client, table, before["id"])) == [99]

    yield from _proxied(mssql_server, body)


@testing.live
@pytest.mark.parametrize("held", _HELD)
def test_a_commit_that_times_out_closes_its_connection(mssql_server: MssqlServer, held: Held):
    """(pyfect) a COMMIT that times out may or may not have committed, and the next borrower
    is not in its transaction"""

    def body(client: mssql.MssqlClientService, proxy: Proxy, table: str):
        [before] = yield from client(_CONNECTION)
        proxy.hold("commit", held)
        error = yield from client.with_transaction(_insert(client, table, 1)).flip()
        assert _timed_out(error, "commitTransaction")
        committed = yield from _replaced(client, table, before["id"])
        # A request that arrives with its cancel may still run.
        assert committed == [1, 99] or (held == "request" and committed == [99])

    yield from _proxied(mssql_server, body)


@testing.live
@pytest.mark.parametrize("held", _HELD)
@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_a_rollback_that_times_out_closes_its_connection(
    mssql_server: MssqlServer, held: Held, failure: str
):
    """(pyfect) the ROLLBACK after a failed body, or after a statement that timed out, times
    out too: the next borrower is not in the transaction"""

    def body(client: mssql.MssqlClientService, proxy: Proxy, table: str):
        [before] = yield from client(_CONNECTION)
        failed: fx.Effect[Any, Any] = (
            fx.fail("body") if failure == "error" else client("WAITFOR DELAY '00:01:00'")
        )
        proxy.hold("rollback", held)
        ex = yield from client.with_transaction(_insert(client, table, 1).and_then(failed)).exit()
        assert isinstance(ex, fx.Failure)
        first, second = ex.cause.defects
        assert first == "body" if failure == "error" else _timed_out(first, "execute")
        assert _timed_out(second, "rollbackTransaction")
        assert (yield from _replaced(client, table, before["id"])) == [99]

    yield from _proxied(mssql_server, body)


_SAVEPOINT_REQUESTS: list[tuple[Operation, str]] = [
    ("save", "createSavepoint"),
    ("rollback to savepoint", "rollbackTransaction"),
]


def _nested(
    client: mssql.MssqlClientService, table: str, operation: Operation
) -> fx.Effect[Any, Any]:
    """A nested transaction that sends ``operation``."""
    insert = _insert(client, table, 2)
    return client.with_transaction(
        insert if operation == "save" else insert.and_then(fx.fail("inner"))
    )


@testing.live
@pytest.mark.parametrize("held", _HELD)
@pytest.mark.parametrize(("operation", "reported"), _SAVEPOINT_REQUESTS)
def test_a_savepoint_request_that_times_out_ends_the_outer_transaction(
    mssql_server: MssqlServer, held: Held, operation: Operation, reported: str
):
    """(pyfect) a savepoint request that times out ends the outer transaction: a body that
    recovers cannot write or commit any more"""

    def body(client: mssql.MssqlClientService, proxy: Proxy, table: str):
        def outer():
            yield from _insert(client, table, 1)
            inner = yield from _nested(client, table, operation).exit()
            assert isinstance(inner, fx.Failure)
            errors: list[Any] = [*inner.cause.failures, *inner.cause.defects]
            assert _timed_out(errors[-1], reported)
            write = yield from _insert(client, table, 3).flip()
            assert isinstance(write.reason.cause, TransactionLost)
            assert write.reason.cause.__cause__ is errors[-1].reason.cause

        [before] = yield from client(_CONNECTION)
        proxy.hold(operation, held)
        error = yield from client.with_transaction(fx.gen(outer)).flip()
        assert isinstance(error, SqlError)
        assert error.reason.operation == "commitTransaction"
        assert isinstance(error.reason.cause, TransactionLost)
        assert isinstance(error.reason.cause.__cause__, RequestTimeout)
        assert "commit" not in proxy.sent
        assert (yield from _replaced(client, table, before["id"])) == [99]

    yield from _proxied(mssql_server, body)


@testing.live
@pytest.mark.parametrize(("operation", "reported"), _SAVEPOINT_REQUESTS)
def test_the_caller_sees_the_savepoint_request_that_timed_out(
    mssql_server: MssqlServer, operation: Operation, reported: str
):
    """(pyfect) the caller gets the savepoint request's own timeout, with nothing added by the
    outer rollback: closing the connection already rolled back"""

    def body(client: mssql.MssqlClientService, proxy: Proxy, table: str):
        [before] = yield from client(_CONNECTION)
        proxy.hold(operation, "reply")
        outer = _insert(client, table, 1).and_then(_nested(client, table, operation))
        ex = yield from client.with_transaction(outer).exit()
        assert isinstance(ex, fx.Failure)
        if operation == "save":
            [error] = ex.cause.failures
            assert not ex.cause.defects
        else:
            inner, error = ex.cause.defects
            assert inner == "inner"
        assert _timed_out(error, reported)
        assert "rollback" not in proxy.sent
        assert (yield from _replaced(client, table, before["id"])) == [99]

    yield from _proxied(mssql_server, body)
