"""Ports of Effect's ``sql-pg/test/PgConnection.test.ts``
(``describe("PgConnection config")``), ``TransactionAcquire.test.ts`` and
the behavior-level titles of ``PgConnection.in-process.test.ts`` (what the
config resolves to), checked against the throwaway server's settings
instead of a scripted server's startup packet.

Adapted: Effect's tests hand the client a ``stream`` factory to see whether
it connects; libpq opens its own sockets, so these point it at a local port
that accepts and closes connections (``ClosingListener``) and count what
arrives. "withTransaction surfaces stream factory failures instead of
defecting" connects to a port nothing listens on; "surfaces startup
transport failures" to one that closes the connection during startup.
"classifies connect failures" gets no ``db.response.status_code``: libpq
reports a refused startup as text, without its SQLSTATE.

Omitted from ``PgConnection.in-process``: the keepalive socket options, TLS
negotiation, the SCRAM, MD5 and cleartext exchanges, ``Terminate``,
``stream`` factories, ``maxMessageSize``, multiplexed writes, prepared
statement names, and the startup and FATAL ``ErrorResponse`` frames only a
scripted server sends: they test the wire protocol, which libpq implements
(a FATAL sent before the server hangs up is checked by "preserves the
server error when a listener backend is terminated" in ``test_pg_pool``).
"""
# pyright: reportPrivateUsage=false

import contextlib
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("psycopg")

import pyfect as fx
from pyfect import redacted, testing
from pyfect.cause import Cause
from pyfect.exit import Failure
from pyfect.sql import pg
from pyfect.sql.error import ConnectionError, SqlError

from ._postgres import (
    PASSWORD,
    ClosingListener,
    PgServer,
    StartupReply,
    refused_port,
    startup_error,
)

_INVALID_STARTUP = [
    {"startup_parameters": {"REPLICATION": "database"}},
    {"startup_parameters": {"client_encoding": "LATIN1"}},
    {"startup_parameters": {"": "value"}},
    {"startup_parameters": {"search_path": "public\0private"}},
    {"startup_options": "-c lock_timeout=2345\0"},
    {"url": redacted.make("postgres://test@localhost/db?options=%00")},
]


def _connect_error(config: pg.PgConnectionConfig):
    return fx.scoped(pg.connection.make(config)).flip()


@testing.effect
def test_rejects_sub_second_keepalive_before_connecting(closing_listener: ClosingListener):
    """rejects sub-second keepalive before connecting"""
    error = yield from _connect_error(
        pg.PgConnectionConfig(
            username="test", host="127.0.0.1", port=closing_listener.port, keep_alive="999 millis"
        )
    )
    assert closing_listener.connections == 0
    assert isinstance(error.reason, ConnectionError)


@pytest.mark.parametrize("fields", _INVALID_STARTUP)
@testing.effect
def test_rejects_invalid_startup_config_before_connecting(
    closing_listener: ClosingListener, fields: dict[str, object]
):
    """rejects invalid startup config %j before connecting"""
    config = pg.PgConnectionConfig(
        username="test",
        host="127.0.0.1",
        port=closing_listener.port,
        **fields,  # pyright: ignore[reportArgumentType]
    )
    error = yield from _connect_error(config)
    assert closing_listener.connections == 0
    assert isinstance(error.reason, ConnectionError)


def _recording() -> tuple[fx.tracer.Tracer, list[fx.tracer.NativeSpan]]:
    spans: list[fx.tracer.NativeSpan] = []

    def make(request: fx.tracer.SpanRequest) -> fx.tracer.NativeSpan:
        span = fx.tracer.NativeSpan(request)
        spans.append(span)
        return span

    return fx.tracer.Tracer(make), spans


def _named(spans: list[fx.tracer.NativeSpan], name: str) -> fx.tracer.NativeSpan:
    (span,) = [span for span in spans if span.name == name]
    return span


def _failure(span: fx.tracer.NativeSpan) -> Cause[object]:
    assert isinstance(span.status, fx.tracer.Ended)
    assert isinstance(span.status.exit, Failure)
    return span.status.exit.cause


@testing.effect
def test_interrupts_a_stalled_password_provider_when_connect_timeout_expires(
    closing_listener: ClosingListener,
):
    """interrupts a stalled password provider when connectTimeout expires"""
    tracer, spans = _recording()
    interrupted: list[bool] = []
    password: fx.Effect[redacted.Redacted[str]] = fx.never.with_span(
        "resolve password"
    ).on_interrupt(fx.sync(lambda: interrupted.append(True)))
    config = pg.PgConnectionConfig(
        username="test",
        host="127.0.0.1",
        port=closing_listener.port,
        password=password,
        connect_timeout="1 second",
    )
    attempt = fx.scoped(pg.connection.make(config)).with_span("caller").flip()
    fiber = yield from attempt.with_tracer(tracer).fork()
    yield from testing.adjust("1 second")
    error = yield from fiber.join()
    assert interrupted == [True]
    assert closing_listener.connections == 0
    assert isinstance(error.reason, ConnectionError)
    assert error.reason.message == "PgConnection: Connection timed out"
    assert error.is_retryable

    span = _named(spans, "sql.connect")
    assert span.kind == "client"
    assert span.parent is _named(spans, "caller")
    assert _named(spans, "resolve password").parent is span
    assert _failure(span)
    assert dict(span.attributes) == {
        "db.system.name": "postgresql",
        "db.namespace": "test",
        "server.address": "127.0.0.1",
        "server.port": closing_listener.port,
        "error.type": "timeout",
    }


def _command_complete(tag: bytes) -> bytes:
    return b"C" + (len(tag) + 5).to_bytes(4) + tag + b"\0"


@pytest.mark.parametrize(
    ("reply", "error_type"),
    [
        pytest.param(
            startup_error("28P01", 'password authentication failed for user "secret"'),
            "auth",
            id="auth",
        ),
        pytest.param(
            startup_error("53300", "secret-server-msg"), "refused", id="startup rejection"
        ),
        pytest.param(b"", "refused", id="socket error"),
        pytest.param(_command_complete(b"SELECT 1"), "other", id="protocol desync"),
    ],
)
@testing.live
def test_classifies_connect_failures_without_exporting_secrets(reply: bytes, error_type: str):
    """classifies connect failures ($name) without exporting secrets"""
    tracer, spans = _recording()
    with contextlib.closing(StartupReply(reply)) as server:
        url = f"postgres://user:super-secret@127.0.0.1:{server.port}/app"
        config = pg.PgConnectionConfig(url=redacted.make(url))
        yield from _connect_error(config).with_tracer(tracer)
    span = _named(spans, "sql.connect")
    assert span.attributes.get("error.type") == error_type
    assert "secret" not in repr(dict(span.attributes)) + _failure(span).pretty()


@testing.live
def test_gives_the_span_of_a_socket_connection_no_address(tmp_path: Path):
    """(pyfect) the sql.connect span of a Unix socket has no server address"""
    tracer, spans = _recording()
    config = pg.PgConnectionConfig(username="test", path=f"{tmp_path}/.s.PGSQL.5432")
    yield from _connect_error(config).with_tracer(tracer)
    assert dict(_named(spans, "sql.connect").attributes) == {
        "db.system.name": "postgresql",
        "db.namespace": "test",
        "error.type": "refused",
    }


@testing.effect
def test_ends_sql_connect_without_error_type_when_the_caller_interrupts():
    """ends sql.connect without error.type when the caller interrupts"""
    tracer, spans = _recording()
    config = pg.PgConnectionConfig(username="test", password=fx.never)
    fiber = yield from fx.scoped(pg.connection.make(config)).with_tracer(tracer).fork()
    yield from fx.yield_now()
    yield from fiber.interrupt()
    span = _named(spans, "sql.connect")
    assert _failure(span).has_interrupts_only
    assert "error.type" not in span.attributes


@pytest.mark.parametrize("sslmode", ["prefer", "allow"])
@testing.live
def test_accepts_sslmode_in_a_url(closing_listener: ClosingListener, sslmode: str):
    """accepts sslmode=%s in a URL"""
    url = f"postgres://user@127.0.0.1:{closing_listener.port}/db?sslmode={sslmode}"
    error = yield from _connect_error(pg.PgConnectionConfig(url=redacted.make(url)))
    assert closing_listener.connections > 0
    assert isinstance(error.reason, ConnectionError)
    assert error.reason.message == "PgConnection: Failed to connect"


@testing.effect
def test_rejects_an_unrecognized_sslmode_before_connecting(closing_listener: ClosingListener):
    """rejects an unrecognized sslmode before connecting"""
    url = f"postgresql://user@127.0.0.1:{closing_listener.port}/db?sslmode=invalid"
    error = yield from _connect_error(pg.PgConnectionConfig(url=redacted.make(url)))
    assert closing_listener.connections == 0
    assert isinstance(error.reason, ConnectionError)
    assert error.reason.message == 'PgConnection: Unrecognized sslmode in URL: "invalid"'


@testing.effect
def test_rejects_a_non_postgres_url_protocol():
    """rejects a non-postgres URL protocol"""
    error = yield from _connect_error(
        pg.PgConnectionConfig(url=redacted.make("mysql://user@localhost/db"))
    )
    assert isinstance(error.reason, ConnectionError)


def _transaction_error(port: int) -> fx.Effect[SqlError, object]:
    def body():
        sql = yield from pg.make(pg.PgPoolConfig(username="test", host="127.0.0.1", port=port))
        return (yield from sql.with_transaction(sql("SELECT 1")).flip())

    return fx.scoped(fx.gen(body)).pipe(fx.provide(fx.reactivity.layer))


@testing.live
def test_with_transaction_surfaces_stream_factory_failures_instead_of_defecting():
    """withTransaction surfaces stream factory failures instead of defecting"""
    error = yield from _transaction_error(refused_port())
    assert isinstance(error, SqlError)
    assert error.reason._tag == "ConnectionError"
    assert error.reason.operation == "connect"


@testing.live
def test_with_transaction_surfaces_startup_transport_failures_instead_of_defecting(
    closing_listener: ClosingListener,
):
    """withTransaction surfaces startup transport failures instead of defecting"""
    error = yield from _transaction_error(closing_listener.port)
    assert isinstance(error, SqlError)
    assert error.reason._tag == "ConnectionError"
    assert error.reason.operation == "connect"
    assert closing_listener.connections > 0


# --- PgConnection.in-process: what reaches the server --------------------------


def _settings(connection: pg.PgConnection) -> fx.Effect[dict[str, Any], SqlError]:
    query = (
        "SELECT current_user AS user, current_database() AS database,"
        " current_setting('application_name') AS application_name,"
        " current_setting('search_path') AS search_path,"
        " current_setting('client_encoding') AS client_encoding,"
        " current_setting('statement_timeout') AS statement_timeout,"
        " current_setting('lock_timeout') AS lock_timeout"
    )
    return connection.query(query).map(lambda result: result.rows[0])


@testing.live
def test_forwards_startup_defaults_and_lets_explicit_fields_override_url_values(
    pg_server: PgServer,
):
    """forwards startup defaults and lets explicit fields override URL values"""
    url = (
        f"postgres://postgres:{PASSWORD}@localhost/postgres"
        "?application_name=url-app&options=-c%20statement_timeout%3D1234"
    )
    config = pg.PgConnectionConfig(
        host="127.0.0.1",
        port=pg_server.port,
        url=redacted.make(url),
        startup_parameters={
            "SEARCH_PATH": "public",
            "CLIENT_ENCODING": "uTf-8",
            "application_name": "named-app",
        },
    )
    settings = yield from _settings((yield from pg.connection.make(config)))
    assert settings == {
        "user": "postgres",
        "database": "postgres",
        "application_name": "named-app",
        "search_path": "public",
        "client_encoding": "UTF8",
        "statement_timeout": "1234ms",
        "lock_timeout": "0",
    }

    explicit = replace(
        config, application_name="explicit-app", startup_options="-c lock_timeout=2345"
    )
    settings = yield from _settings((yield from pg.connection.make(explicit)))
    assert settings["application_name"] == "explicit-app"
    assert (settings["statement_timeout"], settings["lock_timeout"]) == ("0", "2345ms")


@testing.live
def test_lets_url_query_host_and_port_override_the_authority(pg_server: PgServer):
    """lets URL query host and port override the authority"""
    url = (
        f"postgres://postgres:{PASSWORD}@invalid.invalid:1/postgres"
        f"?host=127.0.0.1&port={pg_server.port}"
    )
    connection = yield from pg.connection.make(pg.PgConnectionConfig(url=redacted.make(url)))
    assert (yield from connection.query("SELECT 1 AS one")).rows == [{"one": 1}]


@testing.live
def test_resolves_a_password_effect_for_each_connection(pg_server: PgServer):
    """resolves a password Effect for each connection"""
    calls: list[None] = []

    def password() -> redacted.Redacted[str]:
        calls.append(None)
        return redacted.make(PASSWORD)

    acquire = pg.connection.make(
        pg.PgConnectionConfig(
            host=pg_server.host,
            port=pg_server.port,
            username="postgres",
            password=fx.sync(password),
        )
    )
    yield from fx.scoped(acquire)
    yield from acquire
    assert len(calls) == 2


@testing.live
def test_derives_a_unix_socket_path_from_a_slash_prefixed_host(pg_server: PgServer):
    """derives a unix socket path from a slash-prefixed host"""
    connection = yield from pg.connection.make(
        pg.PgConnectionConfig(host=pg_server.socket_dir, port=pg_server.port, username="postgres")
    )
    rows = (yield from connection.query("SELECT inet_server_addr() IS NULL AS unix")).rows
    assert rows == [{"unix": True}]


@testing.live
def test_lets_explicit_fields_override_url_connection_and_startup_values(pg_server: PgServer):
    """lets explicit fields override URL connection and startup values"""
    url = "postgres://url-user@invalid.invalid:1/url-db?application_name=url-app"
    connection = yield from pg.connection.make(
        pg.PgConnectionConfig(
            url=redacted.make(url),
            host="127.0.0.1",
            port=pg_server.port,
            username="postgres",
            password=redacted.make(PASSWORD),
            database="postgres",
            application_name="explicit-app",
        )
    )
    settings = yield from _settings(connection)
    assert settings["user"] == "postgres"
    assert settings["database"] == "postgres"
    assert settings["application_name"] == "explicit-app"
    assert settings["client_encoding"] == "UTF8"


# The connect is work on psycopg's loop that never ends, so adjust waits
# warning_delay for it and warns before moving time.
@pytest.mark.filterwarnings("ignore::pyfect.testing.BusyFiberWarning")
@testing.effect
def test_treats_url_connect_timeout_0_as_no_timeout():
    """treats URL connect_timeout=0 as no timeout"""
    # A port that completes the TCP handshake and never answers startup.
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()
    port = silent.getsockname()[1]
    url = f"postgres://test@127.0.0.1:{port}/db?connect_timeout=0"
    fiber = yield from _connect_error(pg.PgConnectionConfig(url=redacted.make(url))).fork()
    yield from testing.adjust("6 seconds")
    assert fiber.poll_unsafe() is None
    silent.close()
    error = yield from fiber.join()
    assert isinstance(error.reason, ConnectionError)
    assert error.reason.message == "PgConnection: Failed to connect"
