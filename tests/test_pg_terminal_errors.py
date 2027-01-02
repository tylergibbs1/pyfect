"""PostgreSQL ending a session with ``FATAL`` or ``PANIC`` while its socket stays open: the
running statement fails at once with that error and the connection closes. A backend that ends
sends no ``ReadyForQuery``, which psycopg waits for after every error, so the statement hung
until the socket closed (Effect-TS/effect#11936).

``test_fails_the_query_and_closes_the_socket...`` ports ``PgConnection.in-process.test.ts``'s
"fails the query and closes the socket on ${severity} without waiting for the server"."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("psycopg")

from _pg_fake import Ended, ErrorFields, FakePg, Reply, Then, error, respond

import pyfect as fx
from pyfect import testing
from pyfect.reactivity import layer as reactivity_layer
from pyfect.scope import Scope
from pyfect.sql import pg
from pyfect.sql.error import SqlError, UnknownError
from pyfect.sql.pg.connection import BatchStatement, PgConnection

_MESSAGE = "terminating connection due to transaction timeout"
_FATAL: ErrorFields = (("S", "FATAL"), ("V", "FATAL"), ("C", "25P04"), ("M", _MESSAGE))
_ENDED = Ended(error(_FATAL))
_REFUSED = error((("S", "ERROR"), ("V", "ERROR"), ("C", "42P01"), ("M", "no such table")))


def _connect(server: FakePg, **fields: Any) -> fx.Effect[PgConnection, SqlError, Scope]:
    config = pg.PgConnectionConfig(
        host="127.0.0.1", port=server.port, username="test", database="test", ssl=False, **fields
    )
    return pg.connection.make(config)


def _assert_ended(failure: SqlError) -> None:
    reason = failure.reason
    assert isinstance(reason, UnknownError)
    assert reason.message == "PgConnection: Query failed"
    assert str(reason.cause) == _MESSAGE
    assert getattr(reason.cause, "sqlstate", None) == "25P04"


def _ends_at(doomed: str) -> Callable[[str], Reply]:
    return lambda sql: _ENDED if doomed in sql else respond(sql)


@pytest.mark.parametrize(
    "severity",
    [(("S", "FATAL"),), (("S", "PANIK"), ("V", "PANIC"))],
    ids=["FATAL", "PANIC"],
)
@testing.live
def test_fails_the_query_and_closes_the_socket_without_waiting_for_the_server(
    severity: ErrorFields,
):
    said = error((*severity, ("C", "25P04"), ("M", _MESSAGE)))
    with FakePg(lambda sql: Ended(said)) as server:
        connection = yield from _connect(server)
        failure = yield from connection.query("SELECT pg_sleep(1)").flip()
        _assert_ended(failure)
        assert server.client_closed.wait(5)
        assert connection.is_dead
        # The session's own error, not a generic one, for whatever comes next.
        assert (yield from connection.query("SELECT 1").flip()) is failure


_DOOMED = "SELECT 'doomed'"

_STATEMENTS: dict[str, Callable[[PgConnection], fx.Effect[Any, SqlError]]] = {
    "rows": lambda connection: connection.query(_DOOMED),
    "values": lambda connection: connection.query_values(_DOOMED),
    "text values": lambda connection: connection.query_text_values(_DOOMED),
    "batch": lambda connection: connection.batch(
        [BatchStatement("SELECT 1"), BatchStatement(_DOOMED), BatchStatement("SELECT 2")]
    ),
    "stream": lambda connection: connection.stream(_DOOMED).run_collect(),
}


@pytest.mark.parametrize("run", _STATEMENTS.values(), ids=_STATEMENTS.keys())
@testing.live
def test_every_way_to_run_a_statement_fails_at_once(
    run: Callable[[PgConnection], fx.Effect[Any, SqlError]],
):
    with FakePg(_ends_at("doomed")) as server:
        connection = yield from _connect(server)
        _assert_ended((yield from run(connection).flip()))
        assert server.client_closed.wait(5)
        assert connection.is_dead


@pytest.mark.parametrize("run", _STATEMENTS.values(), ids=_STATEMENTS.keys())
@pytest.mark.parametrize("fails", [False, True], ids=["succeeds", "fails"])
@testing.live
def test_every_way_to_run_a_statement_ends_with_a_sync(
    run: Callable[[PgConnection], fx.Effect[Any, SqlError]], fails: bool
):
    """PostgreSQL starts ``idle_in_transaction_session_timeout`` as it answers a ``Sync`` and
    stops it at whatever message comes next, so one sent after the last ``Sync`` would leave an
    idle transaction open for good."""
    refused = Then(_REFUSED, 0)
    with FakePg(
        lambda sql: refused if fails and "doomed" in sql else respond(sql), ready_after=0.05
    ) as server:
        ran = yield from fx.scoped(_connect(server).flat_map(run)).exit()
        assert isinstance(ran, fx.Failure) is fails
        assert server.client_closed.wait(5)
        assert "".join(server.received).removesuffix("X").endswith("S"), server.received


@pytest.mark.parametrize("named", [False, True], ids=["describing", "preparing"])
@testing.live
def test_a_session_ended_while_a_statement_is_parsed_fails_it_at_once(named: bool):
    """psycopg parses a statement unnamed to describe it, and later by name to keep it."""
    with FakePg(on_parse=lambda name, sql: _ENDED if bool(name) is named else None) as server:
        connection = yield from _connect(server)
        repeated = fx.for_each(range(20), lambda _: connection.query("SELECT 1"))
        _assert_ended((yield from repeated.flip()))
        assert server.client_closed.wait(5)


@testing.live
def test_a_session_ended_while_it_forgets_a_statement_fails_at_once():
    with FakePg(on_close=lambda name: _ENDED) as server:
        connection = yield from _connect(server, prepared_statement_cache_size=1)
        # Prepared once repeated, the second statement evicts the first.
        cycled = fx.for_each(range(40), lambda n: connection.query(f"SELECT {n // 20}"))
        _assert_ended((yield from cycled.flip()))
        assert server.client_closed.wait(5)


@testing.live
def test_a_listener_fails_when_its_idle_session_is_ended():
    with FakePg() as server:
        connection = yield from _connect(server)
        notifications = yield from connection.listen("news")
        server.end_idle(error(_FATAL))
        _assert_ended((yield from notifications.take().flip()))
        assert server.client_closed.wait(5)


@testing.live
def test_a_statement_after_an_idle_session_was_ended_fails_at_once():
    with FakePg() as server:
        connection = yield from _connect(server)
        yield from connection.query("SELECT 1")
        server.end_idle(error(_FATAL))
        _assert_ended((yield from connection.query("SELECT 1").flip()))
        assert server.client_closed.wait(5)


@testing.live
def test_a_pool_replaces_the_ended_session():
    with FakePg(_ends_at("doomed")) as server:
        config = pg.PgPoolConfig(
            host="127.0.0.1",
            port=server.port,
            username="test",
            database="test",
            ssl=False,
            max_connections=1,
        )
        sql = yield from pg.make(config).pipe(fx.provide(reactivity_layer))
        _assert_ended((yield from sql("SELECT 'doomed'").flip()))
        assert (yield from sql("SELECT 1")) == [{"value": "1"}]
        assert server.connections == 2


# --- an ERROR keeps its session ------------------------------------------------------


@pytest.mark.parametrize("run", _STATEMENTS.values(), ids=_STATEMENTS.keys())
@testing.live
def test_a_refused_statement_whose_ready_for_query_comes_late_leaves_the_session_usable(
    run: Callable[[PgConnection], fx.Effect[Any, SqlError]],
):
    """The backend flushes an error before it gets ready again, so the two come apart."""
    late = Then(_REFUSED, seconds=0.2)
    with FakePg(lambda sql: late if "doomed" in sql else respond(sql)) as server:
        connection = yield from _connect(server)
        failure = yield from run(connection).flip()
        assert getattr(failure.reason.cause, "sqlstate", None) == "42P01"
        assert not connection.is_dead
        assert (yield from connection.query("SELECT 1")).rows == [{"value": "1"}]
        assert server.connections == 1


@testing.live
def test_a_batch_refused_before_all_of_it_is_sent_leaves_the_session_usable():
    """PostgreSQL skips whatever follows an error up to a ``Sync``, and the batch stops before
    its own: without one, the session's next statement would be skipped as well."""
    rest = 1000
    statements = [BatchStatement(_DOOMED), *[BatchStatement("SELECT 2")] * rest]
    refused = Then(_REFUSED, 0)
    with FakePg(lambda sql: refused if "doomed" in sql else respond(sql)) as server:
        connection = yield from _connect(server)
        failure = yield from connection.batch(statements).flip()
        assert getattr(failure.reason.cause, "sqlstate", None) == "42P01"
        assert (yield from connection.query("SELECT 1")).rows == [{"value": "1"}]
        assert server.received.count("E") < rest


@testing.live
def test_a_session_ended_right_after_an_error_fails_with_what_ended_it():
    last = Then(_REFUSED, seconds=0.2, ended=_ENDED)
    with FakePg(lambda sql: last) as server:
        connection = yield from _connect(server)
        _assert_ended((yield from connection.query("SELECT 1").flip()))
        assert server.client_closed.wait(5)


@testing.live
def test_a_connection_lost_right_after_an_error_fails_with_the_error():
    last = Then(_REFUSED, seconds=0.2, ended=Ended(b"", hangs_up=True))
    with FakePg(lambda sql: last) as server:
        connection = yield from _connect(server)
        failure = yield from connection.query("SELECT 1").flip()
        assert getattr(failure.reason.cause, "sqlstate", None) == "42P01"
        assert connection.is_dead
