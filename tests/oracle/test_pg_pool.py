"""Ports of Effect's ``sql-pg/test/PgPool.integration.test.ts`` and
``PgPool.in-process.test.ts``, against a throwaway local PostgreSQL
(``_postgres.pg_server``; skipped without one).

Adapted: the late-cancel tests route the pool through ``CancelGate``, a TCP
proxy that holds back cancel requests (Effect's ``LateCancelProxy`` is a
``stream`` factory; libpq sends its cancel to the same address). The
listener tests that Effect runs on a ``multiplex`` pool run on a plain
one: multiplexing is not ported (psycopg runs one statement at a time per
session). "reports a caller-owned connect failure instead of retrying
indefinitely" connects to a port that closes every connection; "fails a
checkout that waits on an exhausted pool past acquireTimeout" uses the real
server.

Omitted:
- "defaults multiplex concurrency to 32", "keeps a multiplexed stream's
  connection to itself", "honours a configured multiplex concurrency",
  "fails a multiplexed reservation that waits on a busy pipeline past
  acquireTimeout", "counts a multiplexed session once however many fibers
  share it": multiplexing is not ported.
- "replaces a fatal session before the next pool.use query": a psycopg
  loader that fails raises from the fetch and leaves the session usable,
  so there is no fatal decode failure to replace.
- "retries a stale background acquisition rather than failing an unrelated
  checkout": needs a scripted server that answers some startups and stalls
  others (a ``stream`` factory).

Adapted: the "PgPool connection spans" tests hold each connect in a paused
``CancelGate`` (Effect's held-startup ``stream`` factory) for 40 ms of real
time (a ``TestClock`` adjustment waits for the held connect, on the SQL
loop thread, to finish), so the connect takes at least 40 ms and starts
when the pool opens the session, just after the statement's span.
"""
# pyright: reportPrivateUsage=false

import threading
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

import pytest

pytest.importorskip("psycopg")

from _gc_census import tracked_of
from _pg_fake import FakePg, Reply, Then, respond
from _pg_fake import error as error_response

import pyfect as fx
from pyfect import redacted, schedule, scope, testing
from pyfect.cause import Interrupted
from pyfect.clock import Clock, ClockService
from pyfect.duration import Duration
from pyfect.exit import Failure
from pyfect.latch import Latch
from pyfect.pool import PoolStats
from pyfect.scope import Scope
from pyfect.sql import pg
from pyfect.sql.client import SqlClient
from pyfect.sql.error import SqlError
from pyfect.sql.pg.connection import PgConnection, Result
from pyfect.sql.statement import SpanNameGenerator, SpanPropagationEnabled

from ._postgres import (
    PASSWORD,
    CancelGate,
    ClosingListener,
    FlakyStartup,
    PgServer,
    wait_until_active,
    wait_until_advisory_lock,
)

_BLOCKED_STREAM = """
  SELECT n FROM generate_series(1, 1000) AS g(n)
  UNION ALL
  SELECT 1001::int4 AS n
  FROM (SELECT pg_advisory_xact_lock($1::int4)) AS blocked
"""

_LOCK = "SELECT pg_advisory_xact_lock($1::int4)"


def _config(server: PgServer, **fields: Any) -> pg.PgPoolConfig:
    return pg.PgPoolConfig(url=server.url, **fields)


def _connect(server: PgServer) -> fx.Effect[PgConnection, SqlError, Scope]:
    return pg.connection.make(pg.PgConnectionConfig(url=server.url))


def _wait_for(event: threading.Event) -> fx.Effect[None]:
    def body() -> Generator[Any, Any]:
        while not event.is_set():
            yield from fx.sleep("10 millis")

    return fx.gen(body)


def _pid(connection: PgConnection) -> int:
    return connection.process_id


# --- PgPool -------------------------------------------------------------------


@testing.live
def test_reuses_checked_out_connections(pg_server: PgServer):
    """reuses checked out connections"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))

    def checking_out():
        connection = yield from pool.get
        result = yield from connection.query("SELECT $1::int4 AS one", [1])
        assert result.rows == [{"one": 1}]
        return connection.process_id

    first = yield from fx.scoped(fx.gen(checking_out))
    second = yield from fx.scoped(fx.gen(checking_out))
    assert first == second


@testing.live
def test_uses_a_connection_once_when_its_ttl_is_zero(pg_server: PgServer):
    """uses a connection once when its TTL is zero"""
    pool = yield from pg.pool.make(_config(pg_server, connection_ttl=0, max_connections=1))
    checkout = fx.scoped(pool.get.map(_pid)).timeout("1 second")
    first = yield from checkout
    second = yield from checkout
    assert first != second


@testing.live
def test_acquires_a_multiplexed_listener_after_registration(pg_server: PgServer):
    """acquires a multiplexed listener after registration"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=2))
    listener = yield from pool.reserve
    notifications = yield from listener.listen("test_channel")
    notifier = yield from pool.get
    assert listener.process_id != notifier.process_id
    yield from notifier.query("SELECT pg_notify($1, $2)", ["test_channel", "hello"])
    notification = yield from notifications.take()
    assert notification.channel == "test_channel"
    assert notification.payload == "hello"
    assert notification.process_id == notifier.process_id


@testing.live
def test_does_not_hand_on_a_listener_registered_through_a_released_pin(pg_server: PgServer):
    """does not hand on a listener registered through a released pin"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    pin_scope = fx.CloseableScope()
    listen_scope = fx.CloseableScope()
    pinned = yield from pool.reserve.pipe(fx.provide_service(Scope, pin_scope))
    yield from pinned.listen("released_pin_listener").pipe(fx.provide_service(Scope, listen_scope))
    yield from pin_scope.close(fx.Success(None))
    yield from listen_scope.close(fx.Success(None))
    channels = yield from fx.scoped(
        pool.reserve.flat_map(
            lambda connection: connection.query("SELECT pg_listening_channels() AS channel")
        )
    )
    assert channels.rows == []


@testing.live
def test_reports_listener_registration_failure_during_acquisition(pg_server: PgServer):
    """reports listener registration failure during acquisition"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    connection = yield from pool.get
    yield from connection.query("BEGIN")
    yield from connection.query("SELECT * FROM effect_missing_relation").flip()
    error = yield from connection.listen("test_channel").flip()
    assert isinstance(error, SqlError)
    # A failed acquisition must release the connection pin.
    yield from connection.query("ROLLBACK")
    result = yield from connection.query("SELECT 1 AS one")
    assert result.rows == [{"one": 1}]


@testing.live
def test_preserves_the_server_error_when_a_listener_backend_is_terminated(pg_server: PgServer):
    """preserves the server error when a listener backend is terminated"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    listener = yield from pool.reserve
    notifications = yield from listener.listen("terminated_listener")
    consumer = yield from scope.fork_scoped(notifications.take())
    terminator = yield from _connect(pg_server)
    yield from terminator.query("SELECT pg_terminate_backend($1)", [listener.process_id])
    error = yield from consumer.join().flip()
    assert isinstance(error, SqlError)
    assert getattr(error.reason.cause, "sqlstate", None) == "57P01"
    assert (yield from listener.query("SELECT 1").flip()) is error


@testing.live
def test_returns_a_multiplexed_reservation_to_shared_circulation(pg_server: PgServer):
    """returns a multiplexed reservation to shared circulation"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    reserve = fx.scoped(pool.reserve.map(_pid))
    get = fx.scoped(pool.get.map(_pid))
    first = yield from reserve
    assert (yield from get) == first
    assert (yield from reserve) == first
    assert (yield from get) == first


@testing.live
def test_interrupt_cancels_an_in_flight_query(pg_server: PgServer):
    """interrupt cancels an in-flight query"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)

    def interrupting():
        connection = yield from pool.get
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [connection.process_id])
        fiber = yield from scope.fork_scoped(connection.query(_LOCK, [connection.process_id]))
        yield from wait_until_advisory_lock(observer, connection.process_id)
        yield from connection.interrupt
        error = yield from fiber.join().flip()
        assert isinstance(error, SqlError)
        assert error.reason._tag == "StatementTimeoutError"
        return connection.process_id

    first = yield from fx.scoped(fx.gen(interrupting).ensuring(blocker.query("ROLLBACK").ignore()))
    second = yield from fx.scoped(pool.get.map(_pid))
    assert second == first


@testing.live
def test_replaces_a_session_whose_pin_is_released_with_a_statement_in_flight(
    pg_server: PgServer,
):
    """replaces a session whose pin is released with a statement in flight"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)
    pin_scope = fx.CloseableScope()
    pinned = yield from pool.reserve.pipe(fx.provide_service(Scope, pin_scope))

    def leaking():
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [pinned.process_id])
        leaked = yield from scope.fork_scoped(pinned.query(_LOCK, [pinned.process_id]))
        yield from wait_until_advisory_lock(observer, pinned.process_id)
        yield from pin_scope.close(fx.Success(None))
        # Freeing the lock lets the leaked statement finish if it still has a session.
        yield from blocker.query("ROLLBACK")
        assert isinstance((yield from leaked.await_exit()), fx.Failure)
        dead = yield from pinned.base.query("SELECT 1").flip()
        assert (
            dead.reason.message == "PgConnection: Pinned connection released with work outstanding"
        )

    yield from fx.gen(leaking).ensuring(blocker.query("ROLLBACK").ignore())

    def next_session():
        connection = yield from pool.reserve
        result = yield from connection.query("SELECT 1 AS ok")
        return connection.process_id, result.rows

    pid, rows = yield from fx.scoped(fx.gen(next_session))
    assert pid != pinned.process_id
    assert rows == [{"ok": 1}]


def _interrupt_with_late_cancel(
    pool: pg.PgPoolService,
    gate: CancelGate,
    blocker: PgConnection,
    observer: PgConnection,
) -> fx.Effect[int, Any]:
    """Interrupt a query blocked on a lock, then let it finish before the
    cancel reaches PostgreSQL; gives the session's process id."""

    def body():
        connection = yield from pool.get
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [connection.process_id])
        query = yield from scope.fork_scoped(connection.query(_LOCK, [connection.process_id]))
        yield from wait_until_advisory_lock(observer, connection.process_id)
        interruption = yield from scope.fork_scoped(query.interrupt())
        yield from _wait_for(gate.intercepted)
        yield from blocker.query("COMMIT")
        yield from interruption.join()
        return connection.process_id

    return fx.scoped(fx.gen(body).ensuring(blocker.query("ROLLBACK").ignore()))


def _late_cancel_pool(gate: CancelGate):
    return pg.pool.make(pg.PgPoolConfig(url=gate.url, max_connections=1))


def _released(gate: CancelGate) -> fx.Effect[None]:
    return fx.sync(gate.release)


@testing.live
def test_replaces_a_pooled_session_after_an_unconfirmed_query_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """replaces a pooled session after an unconfirmed query cancel"""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)

    def body():
        first = yield from _interrupt_with_late_cancel(pool, cancel_gate, blocker, observer)
        second = yield from fx.scoped(pool.get.map(_pid))
        assert second != first
        cancel_gate.release()
        yield from _wait_for(cancel_gate.delivered)

    yield from fx.gen(body).ensuring(_released(cancel_gate))


@testing.live
def test_replaces_a_session_before_pool_use_after_an_unconfirmed_query_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """replaces a session before pool.use after an unconfirmed query cancel"""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)

    def body():
        first = yield from _interrupt_with_late_cancel(pool, cancel_gate, blocker, observer)
        second = yield from pool.use(lambda connection: fx.succeed(connection.process_id))
        assert second != first
        cancel_gate.release()
        yield from _wait_for(cancel_gate.delivered)

    yield from fx.gen(body).ensuring(_released(cancel_gate))


@testing.live
def test_protects_an_active_pool_use_query_from_a_late_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """protects an active pool.use query from a late cancel"""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)
    started = yield from fx.Queue[int].unbounded()
    lock_acquired = yield from fx.Queue[None].unbounded()

    def body():
        yield from _interrupt_with_late_cancel(pool, cancel_gate, blocker, observer)

        def following(connection: PgConnection) -> Generator[Any, Any, Result]:
            yield from started.offer(connection.process_id)
            yield from lock_acquired.take()
            return (
                yield from connection.query(
                    "SELECT 1 AS after FROM pg_advisory_xact_lock($1::int4)",
                    [connection.process_id],
                )
            )

        follow_up = yield from scope.fork_scoped(
            pool.use(lambda connection: fx.gen(lambda: following(connection)))
        )
        follow_up_pid = yield from started.take()
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [follow_up_pid])
        yield from lock_acquired.offer(None)
        yield from wait_until_advisory_lock(observer, follow_up_pid)
        cancel_gate.release()
        yield from _wait_for(cancel_gate.delivered)
        yield from blocker.query("COMMIT")
        result = yield from follow_up.join()
        assert result.rows == [{"after": 1}]

    yield from fx.gen(body).ensuring(
        _released(cancel_gate).and_then(blocker.query("ROLLBACK")).ignore()
    )


@testing.live
def test_retires_an_idle_interrupted_session_before_pool_use(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """retires an idle interrupted session before pool.use"""
    pool = yield from _late_cancel_pool(cancel_gate)
    observer = yield from _connect(pg_server)
    started = yield from fx.Queue[int].unbounded()

    def body():
        def interrupting():
            connection = yield from pool.get
            yield from connection.interrupt
            yield from _wait_for(cancel_gate.intercepted)
            return connection.process_id

        first = yield from fx.scoped(fx.gen(interrupting))

        def following(connection: PgConnection) -> Generator[Any, Any, Result]:
            yield from started.offer(connection.process_id)
            return (yield from connection.query("SELECT 1 AS after FROM pg_sleep(1)"))

        follow_up = yield from scope.fork_scoped(
            pool.use(lambda connection: fx.gen(lambda: following(connection)))
        )
        follow_up_pid = yield from started.take()
        assert follow_up_pid != first
        yield from wait_until_active(observer, follow_up_pid)
        cancel_gate.release()
        yield from _wait_for(cancel_gate.delivered)
        result = yield from follow_up.join()
        assert result.rows == [{"after": 1}]

    yield from fx.gen(body).ensuring(_released(cancel_gate))


@testing.live
def test_replaces_a_pooled_session_after_an_unconfirmed_stream_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """replaces a pooled session after an unconfirmed stream cancel"""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)

    def body():
        def streaming():
            connection = yield from pool.get
            yield from blocker.query("BEGIN")
            yield from blocker.query(_LOCK, [connection.process_id])
            rows = yield from scope.fork_scoped(
                connection.stream(_BLOCKED_STREAM, [connection.process_id]).take(1).run_collect()
            )
            yield from _wait_for(cancel_gate.intercepted)
            yield from blocker.query("COMMIT")
            assert (yield from rows.join()) == [{"n": 1}]
            error = yield from connection.query("SELECT pg_backend_pid()::int4 AS pid").flip()
            assert error.reason._tag == "ConnectionError"
            return connection.process_id

        first = yield from fx.scoped(fx.gen(streaming).ensuring(blocker.query("ROLLBACK").ignore()))

        def replacing():
            replacement = yield from pool.get
            assert replacement.process_id != first
            query = yield from scope.fork_scoped(
                replacement.query("SELECT 1 AS after FROM pg_sleep(1)")
            )
            yield from wait_until_active(blocker, replacement.process_id)
            cancel_gate.release()
            yield from _wait_for(cancel_gate.delivered)
            result = yield from query.join()
            assert result.rows == [{"after": 1}]

        yield from fx.scoped(fx.gen(replacing))

    yield from fx.gen(body).ensuring(_released(cancel_gate))


@testing.live
def test_keeps_a_session_after_a_confirmed_stream_cancel(pg_server: PgServer):
    """keeps a session after a confirmed stream cancel"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    blocker = yield from _connect(pg_server)
    connection = yield from pool.get
    yield from blocker.query("BEGIN")
    yield from blocker.query(_LOCK, [connection.process_id])
    rows = yield from (
        connection.stream(_BLOCKED_STREAM, [connection.process_id])
        .take(1)
        .run_collect()
        .timeout("5 seconds")
    )
    assert rows == [{"n": 1}]
    result = yield from connection.query("SELECT pg_backend_pid()::int4 AS pid")
    assert result.rows == [{"pid": connection.process_id}]
    yield from blocker.query("ROLLBACK")


@testing.live
def test_retires_a_held_session_after_an_unconfirmed_query_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """retires a held session after an unconfirmed query cancel"""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _connect(pg_server)

    def body():
        connection = yield from pool.get
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [connection.process_id])
        query = yield from scope.fork_scoped(connection.query(_LOCK, [connection.process_id]))
        yield from wait_until_advisory_lock(observer, connection.process_id)
        interruption = yield from scope.fork_scoped(query.interrupt())
        yield from _wait_for(cancel_gate.intercepted)
        yield from blocker.query("COMMIT")
        yield from interruption.join()

        error = yield from connection.query("SELECT pg_backend_pid()::int4 AS pid").flip()
        assert error.reason._tag == "ConnectionError"
        cancel_gate.release()
        yield from _wait_for(cancel_gate.delivered)
        replacement = yield from pool.use(
            lambda next_: next_.query("SELECT pg_backend_pid()::int4 AS pid")
        )
        assert replacement.rows[0]["pid"] != connection.process_id

    yield from fx.gen(body).ensuring(
        _released(cancel_gate).and_then(blocker.query("ROLLBACK")).ignore()
    )


def _counter(server: PgServer, name: str) -> fx.Effect[PgConnection, SqlError, Scope]:
    """A connection that made the sequence ``name`` and drops it with the
    scope: a statement that runs ``nextval`` leaves a trace any session
    sees, so a test can tell whether it reached the server."""

    def body():
        connection = yield from _connect(server)
        yield from connection.query(f"DROP SEQUENCE IF EXISTS {name}")
        yield from fx.acquire_release(
            connection.query(f"CREATE SEQUENCE {name}"),
            lambda _, __: connection.query(f"DROP SEQUENCE {name}").ignore(),
        )
        return connection

    return fx.gen(body)


def _ran(observer: PgConnection, name: str) -> fx.Effect[bool, SqlError]:
    return observer.query(f"SELECT is_called FROM {name}").map(lambda r: r.rows[0]["is_called"])


@testing.live
def test_rejects_queued_and_follow_up_queries_on_a_held_checkout_after_an_unconfirmed_cancel(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """PgPool unconfirmed cancellation / rejects queued and follow-up queries on a held
    checkout after an unconfirmed cancel

    Adapted: on the real server through ``CancelGate``; the query that
    finishes before its cancel is one blocked on an advisory lock, and
    ``nextval`` on a sequence shows that no later statement was sent."""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _counter(pg_server, "unconfirmed_queued")

    def body():
        held = yield from pool.get
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [held.process_id])
        original = yield from scope.fork_scoped(held.query(_LOCK, [held.process_id]))
        yield from wait_until_advisory_lock(observer, held.process_id)
        queued = yield from scope.fork_scoped(
            held.query("SELECT nextval('unconfirmed_queued')").flip()
        )
        interruption = yield from scope.fork_scoped(original.interrupt())
        yield from _wait_for(cancel_gate.intercepted)

        yield from blocker.query("COMMIT")
        yield from interruption.join()

        queued_error = yield from queued.join()
        follow_up_error = yield from held.query("SELECT nextval('unconfirmed_queued')").flip()

        assert not (yield from _ran(observer, "unconfirmed_queued"))
        assert queued_error.reason._tag == "ConnectionError"
        assert follow_up_error.reason._tag == "ConnectionError"

    yield from fx.gen(body).ensuring(
        _released(cancel_gate).and_then(blocker.query("ROLLBACK")).ignore()
    )


@testing.live
def test_preserves_a_completed_query_result_and_blocks_an_immediate_follow_up_after_interrupt(
    pg_server: PgServer, cancel_gate: CancelGate
):
    """PgPool unconfirmed cancellation / preserves a completed query result and blocks an
    immediate follow-up after connection.interrupt

    Adapted as the test above."""
    pool = yield from _late_cancel_pool(cancel_gate)
    blocker = yield from _connect(pg_server)
    observer = yield from _counter(pg_server, "unconfirmed_follow_up")

    def body():
        held = yield from pool.get
        yield from blocker.query("BEGIN")
        yield from blocker.query(_LOCK, [held.process_id])

        def sequence():
            first = yield from held.query(_LOCK, [held.process_id])
            second = yield from held.query("SELECT nextval('unconfirmed_follow_up')").flip()
            return first, second

        running = yield from scope.fork_scoped(fx.gen(sequence))
        yield from wait_until_advisory_lock(observer, held.process_id)
        interrupting = yield from scope.fork_scoped(held.interrupt)
        yield from _wait_for(cancel_gate.intercepted)

        yield from blocker.query("COMMIT")
        yield from interrupting.join()

        first, second = yield from running.join()
        assert first.command == "SELECT"
        assert not (yield from _ran(observer, "unconfirmed_follow_up"))
        assert second.reason._tag == "ConnectionError"

    yield from fx.gen(body).ensuring(
        _released(cancel_gate).and_then(blocker.query("ROLLBACK")).ignore()
    )


_CANCELED = error_response((("S", "ERROR"), ("V", "ERROR"), ("C", "57014"), ("M", "canceled")))


@pytest.mark.parametrize(
    ("ending", "cleanup", "sessions"),
    [(respond("BEGIN"), [], 2), (Then(_CANCELED, seconds=0), ["ROLLBACK"], 1)],
    ids=["succeeds despite the cancel", "cancelled"],
)
@testing.live
def test_an_interrupt_ends_a_begin_the_server_has_not_answered(
    ending: Reply, cleanup: list[str], sessions: int
):
    """PgPool unconfirmed cancellation / retires a session when BEGIN succeeds despite
    cancellation

    Adapted: the backend is ``FakePg``. (pyfect) A confirmed cancel keeps the session."""
    begun, cancelled = threading.Event(), threading.Event()
    statements: list[str] = []

    def answer(sql: str) -> Reply:
        statements.append(sql)
        if sql != "BEGIN":
            return respond(sql)
        begun.set()
        # Answers in the end without a cancel too, so a BEGIN no interrupt reaches fails the
        # test instead of hanging it.
        return ending if cancelled.wait(3) else respond(sql)

    with FakePg(answer, on_cancel=cancelled.set) as server:
        config = pg.PgPoolConfig(
            host="127.0.0.1",
            port=server.port,
            username="test",
            database="test",
            ssl=False,
            max_connections=1,
        )
        sql = yield from pg.make(config).pipe(fx.provide(fx.reactivity.layer))
        transaction = yield from sql.with_transaction(
            fx.sync(lambda: statements.append("body"))
        ).fork()
        yield from _wait_for(begun)
        yield from transaction.interrupt()
        ex = yield from transaction.await_exit()
        assert cancelled.is_set()
        assert isinstance(ex, Failure)
        assert ex.cause.has_interrupts_only
        assert statements == ["BEGIN", *cleanup]
        assert (yield from sql("SELECT 1")) == [{"value": "1"}]
        assert server.connections == sessions


@testing.live
def test_replaces_connections_that_die(pg_server: PgServer):
    """replaces connections that die"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    first = yield from fx.scoped(pool.get.map(_pid))
    terminator = yield from _connect(pg_server)
    yield from terminator.query("SELECT pg_terminate_backend($1)", [first])

    def checking():
        connection = yield from pool.get
        alive = isinstance((yield from connection.query("SELECT 1 AS one").exit()), fx.Success)
        return connection.process_id if alive and connection.process_id != first else None

    while True:
        replaced = yield from fx.scoped(fx.gen(checking))
        if replaced is not None:
            assert replaced != first
            break
        yield from fx.sleep("10 millis")


@testing.live
def test_invalidates_a_reserved_connection(pg_server: PgServer):
    """invalidates a reserved connection"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=2))
    reserved = yield from pool.reserve
    yield from pool.invalidate(reserved)
    replacement = yield from pool.get
    assert replacement.process_id != reserved.process_id


@testing.live
def test_admits_a_waiting_checkout_when_a_reserved_connection_dies(pg_server: PgServer):
    """admits a waiting checkout when a reserved connection dies"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    reserved = yield from pool.reserve
    waiter = yield from scope.fork_scoped(
        fx.scoped(pool.get.flat_map(lambda connection: connection.query("SELECT 1 AS ok")))
    )
    yield from fx.sleep("10 millis")
    # The reservation is still held when its connection dies, so nothing
    # returns the connection to the pool.
    yield from reserved.query("SELECT pg_terminate_backend(pg_backend_pid())").ignore()
    result = yield from waiter.join()
    assert result.rows == [{"ok": 1}]


@testing.live
def test_returns_a_borrowed_session_on_success_failure_and_interruption(pg_server: PgServer):
    """returns a borrowed session on success, failure, and interruption"""
    # A pool of one: a lease that is not returned hangs the next borrow.
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    ok = yield from pool.use(lambda connection: connection.query("SELECT 1 AS ok"))
    assert ok.rows == [{"ok": 1}]
    failed = yield from pool.use(lambda connection: connection.query("SELECT * FROM nope")).exit()
    assert isinstance(failed, fx.Failure)
    running = yield from scope.fork_scoped(
        pool.use(lambda connection: connection.query("SELECT pg_sleep(30)"))
    )
    yield from fx.sleep("10 millis")
    yield from running.interrupt()
    again = yield from pool.use(lambda connection: connection.query("SELECT 2 AS ok"))
    assert again.rows == [{"ok": 2}]


@testing.live
def test_borrows_around_a_connection_that_has_to_be_replaced(pg_server: PgServer):
    """borrows around a connection that has to be replaced"""
    pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
    first = yield from pool.use(
        lambda connection: connection.query("SELECT 1 AS ok").as_(connection.process_id)
    )
    yield from pool.use(
        lambda connection: connection.query("SELECT pg_terminate_backend(pg_backend_pid())")
    ).ignore()
    yield from fx.sleep("500 millis")
    second = yield from pool.use(
        lambda connection: connection.query("SELECT 2 AS ok").as_(connection.process_id)
    )
    assert second != first


# --- PgPool failed startup / acquireTimeout ------------------------------------


@testing.live
def test_reports_a_caller_owned_connect_failure_instead_of_retrying_indefinitely(
    closing_listener: ClosingListener,
):
    """reports a caller-owned connect failure instead of retrying indefinitely"""
    pool = yield from pg.pool.make(
        pg.PgPoolConfig(
            username="test", host="127.0.0.1", port=closing_listener.port, max_connections=1
        )
    )
    error = yield from pool.get.flip()
    assert error.reason._tag == "ConnectionError"
    assert error.reason.operation == "connect"
    assert closing_listener.connections == 1


@testing.live
def test_connect_retry_schedule_retries_connect_failures_until_one_is_not_retryable():
    """connectRetrySchedule retries connect failures until one is not retryable"""
    server = FlakyStartup()

    def body():
        pool = yield from pg.pool.make(
            pg.PgPoolConfig(
                username="test",
                host="127.0.0.1",
                port=server.port,
                ssl=False,
                max_connections=1,
                connect_retry_schedule=schedule.recurs(5),
            )
        )
        error = yield from pool.get.flip()
        assert error.reason._tag == "AuthenticationError"
        assert server.connections == 2

    yield from fx.gen(body).ensuring(fx.sync(server.close))


@testing.effect
def test_fails_a_checkout_that_waits_on_an_exhausted_pool_past_acquire_timeout(
    pg_server: PgServer,
):
    """fails a checkout that waits on an exhausted pool past acquireTimeout"""

    def body():
        sql = yield from pg.make(
            _config(pg_server, max_connections=1, acquire_timeout="100 millis")
        )
        yield from sql.reserve
        statement = yield from sql("SELECT 1").flip().fork()
        transaction = yield from sql.with_transaction(sql("SELECT 1")).flip().fork()
        yield from testing.adjust("100 millis")
        for fiber in (statement, transaction):
            error = yield from fiber.join()
            assert error.reason._tag == "ConnectionError"
            assert error.reason.operation == "acquireConnection"

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(fx.reactivity.layer))


def test_a_released_client_interrupts_naming_the_closed_pool(pg_server: PgServer) -> None:
    """pyfect: a ``SqlClient`` kept past its layer (``.pipe(provide(layer))``)
    interrupts as Effect's ``Pool.get`` does, and says the pool is closed."""

    @fx.fn
    def program():
        sql = yield from SqlClient().pipe(fx.provide(pg.client.layer(_config(pg_server))))
        return (yield from sql("SELECT 1").timeout("5 seconds").exit())

    exit_ = fx.run_blocking(scope.scoped(program()).or_die())
    assert isinstance(exit_, Failure) and exit_.cause.has_interrupts_only, exit_
    error = exit_.cause.squash()
    assert isinstance(error, Interrupted)
    assert "because the Pool is closed" in "\n".join(error.__notes__)


# --- PgPool connection spans --------------------------------------------------


def _recording() -> tuple[fx.tracer.Tracer, list[fx.tracer.NativeSpan]]:
    spans: list[fx.tracer.NativeSpan] = []

    def make(request: fx.tracer.SpanRequest) -> fx.tracer.NativeSpan:
        span = fx.tracer.NativeSpan(request)
        spans.append(span)
        return span

    return fx.tracer.Tracer(make), spans


def _accepted(gate: CancelGate, count: int) -> fx.Effect[None]:
    """Wait until ``gate`` took ``count`` connections."""

    def body() -> Generator[Any, Any]:
        while gate.accepted < count:
            yield from fx.sleep("1 millis")

    return fx.gen(body)


def _named(spans: list[fx.tracer.NativeSpan], name: str) -> list[fx.tracer.NativeSpan]:
    return [span for span in spans if span.name == name]


@dataclass(frozen=True)
class _FirstCheckout:
    attempts: list[fx.tracer.NativeSpan]
    """The ``sql.connect`` spans."""
    connects: list[fx.tracer.NativeSpan]
    """The ``db.connect`` spans."""
    first: fx.tracer.NativeSpan


def _first_checkout(
    gate: CancelGate,
    checkout: Any,
    *,
    acquire_timeout: float | None = None,
    propagate: bool = True,
    timing: bool = True,
) -> fx.Effect[_FirstCheckout, Any]:
    """A statement whose checkout opens the pool's first session, the
    connect answered after 40 ms, then a second statement on that session."""
    tracer, spans = _recording()

    def body():
        pool = yield from pg.pool.make(
            pg.PgPoolConfig(
                url=gate.url,
                max_connections=1,
                acquire_timeout=None
                if acquire_timeout is None
                else fx.duration.seconds(acquire_timeout),
            )
        ).with_span("pool startup")
        gate.pause()
        first = yield from fx.scoped(checkout(pool)).with_span("first statement").fork()
        yield from _accepted(gate, gate.accepted + 1)
        yield from fx.sleep("40 millis")
        gate.resume()
        yield from first.join()
        yield from fx.scoped(pool.get).with_span("second statement")
        return _FirstCheckout(
            attempts=_named(spans, "sql.connect"),
            connects=_named(spans, "db.connect"),
            first=_named(spans, "first statement")[0],
        )

    return (
        fx.scoped(fx.gen(body))
        .pipe(fx.provide_service(fx.tracer.TracerTimingEnabled, timing))
        .with_tracer(tracer)
        .pipe(fx.provide_service(SpanPropagationEnabled, propagate))
    )


@pytest.mark.parametrize("pool_traced", [True, False])
@testing.live
def test_parents_a_connection_opened_by_a_pooled_password_provider_under_the_providers_span(
    pg_server: PgServer, pool_traced: bool
):
    """PgPool connection spans / parents a connection opened by a pooled password provider under
    the provider's span (pool traced: %s)"""
    tracer, spans = _recording()
    password = (
        fx.scoped(_connect(pg_server))
        .or_die()
        .as_(redacted.make(PASSWORD))
        .with_span("resolve password")
        .with_tracer_enabled(True)
    )

    def body():
        pool = yield from pg.pool.make(_config(pg_server, password=password)).with_tracer_enabled(
            pool_traced
        )
        yield from pool.get

    yield from fx.scoped(fx.gen(body)).with_tracer(tracer)
    (provider,) = _named(spans, "resolve password")
    attempts = _named(spans, "sql.connect")
    assert len(attempts) == (2 if pool_traced else 1)
    if pool_traced:
        assert attempts[0].parent is None
    assert attempts[-1].parent is provider


@testing.live
def test_opens_a_session_without_a_connection_span_only_for_untraced_checkouts(
    pg_server: PgServer,
):
    """PgPool connection spans / opens a session without a connection span only for untraced
    checkouts"""
    tracer, spans = _recording()

    def untraced(pool: pg.PgPoolService, f: fx.Effect[object] = fx.void):
        return pool.use(lambda _: f).with_tracer_enabled(False)

    def until(ready: Callable[[PoolStats], bool], pool: pg.PgPoolService) -> fx.Effect[None]:
        def body() -> Generator[Any, Any]:
            while not ready((yield from pool.stats)):
                yield from fx.sleep("1 millis")

        return fx.gen(body)

    def body():
        # A cold connect, then the replacement of the session past its TTL.
        ttl = yield from pg.pool.make(_config(pg_server, connection_ttl="20 millis"))
        yield from untraced(ttl)
        yield from fx.sleep("40 millis")
        yield from untraced(ttl)

        # A traced borrower queued behind an untraced one may receive the replacement.
        pool = yield from pg.pool.make(_config(pg_server, max_connections=1))
        held = Latch(False)
        retire = Latch(False)
        holder = (
            yield from pool.use(
                lambda connection: (
                    held.open().and_then(retire.wait()).and_then(pool.invalidate(connection))
                )
            )
            .with_tracer_enabled(False)
            .fork()
        )
        yield from held.wait()
        both = fx.all(untraced(pool), pool.use(lambda _: fx.void), concurrency="unbounded")
        borrowers = yield from both.fork()
        yield from until(lambda stats: stats.pending == 2, pool)
        yield from retire.open()
        yield from holder.join()
        yield from borrowers.join()
        assert len(_named(spans, "sql.connect")) == 1

        # A refill nobody waits for keeps its span while an untraced callback holds a session.
        warm = yield from pg.pool.make(_config(pg_server, min_connections=2))
        yield from until(lambda stats: stats.idle == 2, warm)
        opened = len(_named(spans, "sql.connect"))
        busy = Latch(False)
        done = Latch(False)
        user = yield from untraced(warm, busy.open().and_then(done.wait())).fork()
        yield from busy.wait()
        yield from warm.invalidate((yield from fx.scoped(warm.get)))
        yield from until(lambda stats: stats.idle >= 1, warm)
        refilled = len(_named(spans, "sql.connect")) - opened
        yield from done.open()
        yield from user.join()
        assert refilled == 1

    yield from fx.scoped(fx.gen(body)).with_tracer(tracer)


@testing.live
def test_reports_the_connect_a_statement_waited_for_under_its_span(cancel_gate: CancelGate):
    """PgPool connection spans / reports the connect a statement waited for under its span, only
    with propagation and timing"""

    def use(pool: pg.PgPoolService) -> fx.Effect[None, SqlError]:
        return pool.use(lambda _: fx.void)

    def reserve(pool: pg.PgPoolService) -> fx.Effect[PgConnection, SqlError, Scope]:
        return pool.reserve

    for checkout, acquire_timeout in ((use, None), (use, 1.0), (reserve, None)):
        seen = yield from _first_checkout(cancel_gate, checkout, acquire_timeout=acquire_timeout)
        (attempt,) = seen.attempts
        assert attempt.parent is None
        (connect,) = seen.connects
        assert connect.parent is seen.first
        assert connect.status.start_time >= seen.first.status.start_time
        connect_time = connect.attributes.get("db.client.connection.connect_time_ms")
        assert isinstance(connect_time, float)
        assert connect_time >= 40
        assert connect.attributes.get("db.system.name") == "postgresql"
        assert connect.kind == "client"
        assert [link.span.span_id for link in connect.links] == [attempt.span_id]
    unpropagated = yield from _first_checkout(cancel_gate, use, propagate=False)
    assert unpropagated.connects == []
    assert len(unpropagated.attempts) == 1
    untimed = yield from _first_checkout(cancel_gate, use, timing=False)
    assert untimed.connects == []


@testing.live
def test_reports_no_connect_for_a_session_that_was_ready_before_the_statement(
    pg_server: PgServer,
):
    """PgPool connection spans / reports no connect for a session that was ready before the
    statement"""
    tracer, spans = _recording()

    def body():
        pool = yield from pg.pool.make(_config(pg_server, min_connections=1, max_connections=2))
        # The background session gives no signal when it is ready.
        yield from fx.sleep("200 millis")

        def statements():
            yield from pool.get.with_span("ready statement")
            waiting = yield from fx.scoped(pool.get).with_span("waiting statement").fork()
            yield from waiting.join()

        yield from fx.scoped(fx.gen(statements))
        connects = [s for s in spans if s.name == "db.connect"]
        assert len(connects) == 1
        waiting = next(s for s in spans if s.name == "waiting statement")
        assert connects[0].parent is waiting

    yield from (
        fx.scoped(fx.gen(body))
        .with_tracer(tracer)
        .pipe(fx.provide_service(SpanPropagationEnabled, True))
    )


def _ensure_span_metadata_databases(server: PgServer) -> None:
    """The databases (and the ``app_user`` role) the span metadata cases
    connect to, on the shared server."""
    import psycopg

    with psycopg.connect(server.uri, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'app_user'").fetchone() is None:
            conn.execute("CREATE ROLE app_user LOGIN PASSWORD 'postgres'")
        for database in ("app", "query_db", "explicit_db", "app_user"):
            found = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (database,)
            ).fetchone()
            if found is None:
                conn.execute(f'CREATE DATABASE "{database}" OWNER app_user')


# Effect's cases, on the real server: the URL's host and port are the server's
# wherever Effect's are the ones the client reports. Each case: whether the
# client is single-connection, the URL (``{port}`` is the server's), whether
# host, port and database are also given as options, the configured span
# attributes, and the database and address reported.
_SPAN_METADATA = [
    pytest.param(
        False,
        "postgres://postgres:postgres@127.0.0.1:{port}/app",
        False,
        {},
        ("app", "app", "127.0.0.1"),
        id="pooled URL-only",
    ),
    pytest.param(
        True,
        "postgres://postgres:postgres@127.0.0.1:{port}/app",
        False,
        {},
        ("app", "app", "127.0.0.1"),
        id="single-connection URL-only",
    ),
    pytest.param(
        False,
        "postgres://postgres:postgres@original:5433/original"
        "?host=127.0.0.1&port={port}&dbname=query_db",
        False,
        {},
        ("query_db", "query_db", "127.0.0.1"),
        id="URL query parameters override authority and path",
    ),
    pytest.param(
        False,
        "postgres://postgres:postgres@original:5433/original?host=query&port=55416&dbname=query_db",
        True,
        {},
        ("explicit_db", "explicit_db", "127.0.0.1"),
        id="explicit options override URL query parameters",
    ),
    pytest.param(
        False,
        "postgres://127.0.0.1:{port}/?user=app_user&password=postgres",
        False,
        {},
        ("app_user", "app_user", "127.0.0.1"),
        id="omitted database defaults to URL username",
    ),
    pytest.param(
        False,
        "postgres://postgres:postgres@127.0.0.1:{port}/postgres",
        False,
        {"db.namespace": "orders", "server.address": "orders-db", "db.query.text": "override"},
        ("orders", "orders", "orders-db"),
        id="spanAttributes override connection defaults while preserving statement attributes",
    ),
]


@testing.live
def test_overrides_query_text_values_span_names_with_span_name_generator(pg_server: PgServer):
    """PgPool connection spans / overrides queryTextValues span names with SpanNameGenerator
    while keeping attributes"""
    _ensure_span_metadata_databases(pg_server)
    tracer, spans = _recording()
    port = pg_server.port
    config = pg.PgPoolConfig(
        url=redacted.make(f"postgres://postgres:postgres@127.0.0.1:{port}/app"), prepare=False
    )

    def body():
        sql = yield from pg.make(config)
        yield from sql.query_text_values("SELECT 1")
        yield from sql.query_text_values("SELECT 1").pipe(
            fx.provide_service(SpanNameGenerator, lambda _: "sql.execute")
        )
        assert [
            [
                span.name,
                span.attributes.get("db.namespace"),
                span.attributes.get("server.address"),
                span.attributes.get("server.port"),
            ]
            for span in spans
            if "db.query.text" in span.attributes
        ] == [
            ["app", "app", "127.0.0.1", port],
            ["sql.execute", "app", "127.0.0.1", port],
        ]

    yield from fx.scoped(fx.gen(body)).with_tracer(tracer).pipe(fx.provide(fx.reactivity.layer))


@testing.live
@pytest.mark.parametrize(
    ("single", "url", "explicit", "span_attributes", "expected"), _SPAN_METADATA
)
def test_query_span_metadata(  # noqa: PLR0917 (one parameter per case field)
    pg_server: PgServer,
    single: bool,
    url: str,
    explicit: bool,
    span_attributes: dict[str, object],
    expected: tuple[str, str, str],
):
    """PgPool connection spans / query span metadata: $name"""
    _ensure_span_metadata_databases(pg_server)
    tracer, spans = _recording()
    port = pg_server.port
    options: dict[str, Any] = (
        {"host": "127.0.0.1", "port": port, "database": "explicit_db"} if explicit else {}
    )
    config = pg.PgPoolConfig(
        url=redacted.make(url.format(port=port)), span_attributes=span_attributes, **options
    )

    def body():
        sql: pg.PgClientService = yield from (pg.make_client(config) if single else pg.make(config))
        yield from sql("SELECT 1")
        span = next(span for span in spans if "db.query.text" in span.attributes)
        assert [
            span.name,
            span.attributes.get("db.namespace"),
            span.attributes.get("server.address"),
            span.attributes.get("server.port"),
        ] == [*expected, port]
        assert span.attributes.get("db.query.text") == "SELECT 1"

    yield from (fx.scoped(fx.gen(body)).with_tracer(tracer).pipe(fx.provide(fx.reactivity.layer)))


def _dead_sessions(url: object) -> int:
    import gc

    gc.collect()
    return sum(1 for o in tracked_of(PgConnection) if o.config.url == url and o.is_dead)


@testing.live
def test_forgets_the_connect_of_a_session_closed_before_its_first_checkout(
    cancel_gate: CancelGate,
):
    """Effect keeps connect times in a WeakMap: a session the pool closes
    before anyone checked it out (here, opened for a checkout that timed
    out and then idle past ``idle_timeout``) is not kept alive by them."""

    def body():
        pool = yield from pg.pool.make(
            pg.PgPoolConfig(
                url=cancel_gate.url,
                max_connections=1,
                idle_timeout="50 millis",
                acquire_timeout="50 millis",
            )
        )
        cancel_gate.pause()
        timed_out = yield from fx.scoped(pool.get).exit()
        assert isinstance(timed_out, Failure)
        cancel_gate.resume()
        yield from _accepted(cancel_gate, 1)
        # Long enough for the connect to land and the idle session to close.
        yield from fx.sleep("500 millis")
        assert _dead_sessions(cancel_gate.url) == 0
        del pool

    yield from fx.scoped(fx.gen(body))


@testing.live
def test_reports_a_cold_transactions_connect_and_control_statements_under_its_span(
    pg_server: PgServer,
):
    """PgPool connection spans / reports a cold transaction's connect and control statements
    under its transaction span"""
    tracer, spans = _recording()

    def body():
        sql = yield from pg.make(_config(pg_server, max_connections=1, prepare=False))
        yield from sql.with_transaction(fx.void).with_span("outer")
        (transaction,) = [s for s in spans if s.name == "sql.transaction"]
        names = ["db.connect", "BEGIN postgres", "COMMIT postgres"]
        assert [[s.parent for s in spans if s.name == name] for name in names] == [
            [transaction],
            [transaction],
            [transaction],
        ]

    yield from (
        fx.scoped(fx.gen(body))
        .pipe(fx.provide(fx.reactivity.layer))
        .with_tracer(tracer)
        .pipe(fx.provide_service(SpanPropagationEnabled, True))
    )


def _counted_password() -> tuple[list[int], fx.Effect[redacted.Redacted[str]]]:
    """A password provider that counts the sessions the pool opens."""
    opened = [0]

    def provide() -> redacted.Redacted[str]:
        opened[0] += 1
        return redacted.make(PASSWORD)

    return opened, fx.sync(provide)


@testing.live
def test_retires_a_session_left_in_a_pin_owned_transaction(pg_server: PgServer):
    """PgPool pin release / retires a session left in a pin-owned transaction without retiring
    closed or caller-owned ones

    Adapted: on the real server; a password provider counts the sessions opened."""
    opened, password = _counted_password()

    def status(conn: PgConnection) -> fx.Effect[bool, SqlError]:
        # Whether a transaction block is open: only inside one can a savepoint be set.
        probe = conn.query("SAVEPOINT probe", [], False).and_then(
            conn.query("RELEASE SAVEPOINT probe", [], False)
        )
        return probe.exit().map(lambda exit_: isinstance(exit_, fx.Success))

    def body():
        pool = yield from pg.pool.make(
            _config(pg_server, max_connections=1, password=password, prepare=False)
        )

        def committed():
            conn = yield from pool.reserve
            yield from conn.query("BEGIN")
            yield from conn.query("COMMIT")

        yield from fx.scoped(fx.gen(committed))

        # Caller-owned transaction: it stays open and COMMIT fails if the pin retired the session.
        def caller_owned():
            conn = yield from pool.get
            yield from conn.query("BEGIN")
            yield from fx.scoped(conn.pin)
            assert (yield from status(conn))
            yield from conn.query("COMMIT")

        yield from fx.scoped(fx.gen(caller_owned))
        assert opened[0] == 1

        yield from fx.scoped(pool.reserve.flat_map(lambda conn: conn.query("BEGIN")))

        def next_checkout():
            conn = yield from pool.get
            assert not (yield from status(conn))

        yield from fx.scoped(fx.gen(next_checkout))
        assert opened[0] == 2

    yield from fx.scoped(fx.gen(body))


@testing.live
def test_closes_a_pool_use_callbacks_scope_with_the_callback_on_a_ttl_pool(pg_server: PgServer):
    """PgPool connectionTTL / closes a pool.use callback's scope with the callback on a TTL
    pool"""

    def body():
        pool = yield from pg.pool.make(
            _config(pg_server, max_connections=1, connection_ttl="1 day", prepare=False)
        )
        # Left to the test's scope, the pin would block the next statement.
        yield from pool.use(lambda conn: conn.pin)
        yield from pool.use(lambda conn: conn.query("SELECT 1", [], False)).timeout("250 millis")

    yield from fx.scoped(fx.gen(body))


@dataclass
class _HookedClock:
    """A clock that runs ``on_read``, once, at its next monotonic read (the
    pool's expiry check)."""

    inner: ClockService
    on_read: Callable[[], None] | None = None

    def current_time_millis_unsafe(self) -> float:
        return self.inner.current_time_millis_unsafe()

    def monotonic_unsafe(self) -> float:
        hook, self.on_read = self.on_read, None
        if hook is not None:
            hook()
        return self.inner.monotonic_unsafe()

    def now_nanos_unsafe(self) -> int:
        return self.inner.now_nanos_unsafe()

    def monotonic_nanos_unsafe(self) -> int:
        return self.inner.monotonic_nanos_unsafe()

    def sleep(self, duration: Duration) -> fx.Effect[None]:
        return self.inner.sleep(duration)


@testing.live
@pytest.mark.parametrize("name", ["pool.get", "pool.use"])
def test_does_not_strand_an_expired_lease_when_a_ttl_checkout_is_interrupted(
    pg_server: PgServer, name: str
):
    """PgPool connectionTTL / does not strand an expired lease when a TTL checkout is
    interrupted at the expiry check ($name)

    Adapted: the expiry check reads the monotonic clock (Effect's reads the wall
    clock); a password provider counts the sessions opened."""
    opened, password = _counted_password()
    clock = _HookedClock((yield from Clock()))

    def body():
        pool = yield from pg.pool.make(
            _config(
                pg_server, max_connections=1, connection_ttl=0, password=password, prepare=False
            )
        )
        check_out: fx.Effect[object, SqlError, Scope] = (
            pool.get if name == "pool.get" else pool.use(lambda _: fx.void)
        )
        yield from pool.use(lambda conn: conn.query("SELECT 1", [], False))

        interrupted_at_expiry = [False]
        checkout: list[fx.Fiber[Any, Any]] = []

        def at_expiry() -> None:
            interrupted_at_expiry[0] = True
            checkout[0].interrupt_as_unsafe(None)

        clock.on_read = at_expiry
        checkout.append((yield from fx.scoped(check_out).fork()))
        yield from checkout[0].await_exit()
        assert interrupted_at_expiry[0]

        yield from pool.use(lambda conn: conn.query("SELECT 2", [], False)).timeout("250 millis")
        assert opened[0] == 2

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide_service(Clock, clock))


# --- PgClient failed transaction cleanup ------------------------------------------


@testing.live
def test_does_not_reuse_a_session_left_in_an_aborted_transaction(pg_server: PgServer):
    """PgClient failed transaction cleanup / does not reuse a session left in an aborted
    transaction

    Adapted: the server is real, so its COMMIT is rejected before it runs by losing the
    prepared ``COMMIT`` (``DEALLOCATE ALL`` where psycopg cannot see it, as a transaction
    pooler moving the session would), and a cleanup that leaves the transaction aborted is a
    pin released inside one (Effect's backend cancels the ``ROLLBACK``)."""

    def body():
        sql = yield from pg.make(_config(pg_server, max_connections=1))
        # Prepares BEGIN and COMMIT, then loses them.
        yield from sql.with_transaction(fx.void)
        # psycopg forgets its prepared statements when it sees DEALLOCATE ALL.
        yield from sql("DO $$ BEGIN EXECUTE 'DEALLOCATE ALL'; END $$").unprepared
        commit = yield from sql.with_transaction(fx.void).exit()
        assert isinstance(commit, Failure)
        assert not commit.cause.has_dies
        error = commit.cause.squash()
        assert isinstance(error, SqlError)
        assert (yield from sql("SELECT 1 AS value")) == [{"value": 1}]

        def aborted():
            conn = yield from sql.reserve
            [row] = yield from conn.execute_unprepared("SELECT pg_backend_pid() AS pid", (), None)
            yield from conn.execute_unprepared("BEGIN", (), None)
            yield from conn.execute_unprepared("SELECT 1 / 0", (), None).exit()
            return row["pid"]

        before = yield from fx.scoped(fx.gen(aborted))
        [after] = yield from sql("SELECT 1 AS value, pg_backend_pid() AS pid")
        assert after["value"] == 1
        assert after["pid"] != before

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(fx.reactivity.layer))


# --- pool stats -----------------------------------------------------------------


@testing.live
def test_pg_client_make_reports_the_occupancy_of_its_pool(pg_server: PgServer):
    """pool stats / PgClient.make reports the occupancy of its pool"""

    def body():
        sql = yield from pg.make(_config(pg_server, max_connections=3))
        assert (yield from sql.pool_stats) == PoolStats(
            idle=0, used=0, acquiring=0, pending=0, min=0, max=3
        )

        def reserved():
            yield from sql.reserve
            stats = yield from sql.pool_stats
            assert stats == PoolStats(idle=0, used=1, acquiring=0, pending=0, min=0, max=3)

        yield from fx.scoped(fx.gen(reserved))
        assert (yield from sql.pool_stats) == PoolStats(
            idle=1, used=0, acquiring=0, pending=0, min=0, max=3
        )

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(fx.reactivity.layer))


@testing.live
def test_pg_client_make_client_reports_its_one_session_as_permanently_leased(
    pg_server: PgServer,
):
    """pool stats / PgClient.makeClient reports its one session as permanently leased"""

    def body():
        sql = yield from pg.make_client(pg.PgClientConfig(url=pg_server.url))
        # The snapshot describes the session, not statement activity, so it does
        # not change while work runs on it.
        leased = PoolStats(idle=0, used=1, acquiring=0, pending=0, min=1, max=1)
        assert (yield from sql.pool_stats) == leased

        def reserved():
            yield from sql.reserve
            assert (yield from sql.pool_stats) == leased

        yield from fx.scoped(fx.gen(reserved))

    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(fx.reactivity.layer))
