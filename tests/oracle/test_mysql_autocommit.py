"""(pyfect) A new MySQL connection has the autocommit its client asked for, read from the server.

On a server whose global ``autocommit`` is off, the session starts with it off while the
server's greeting says it is on. asyncmy sends ``SET AUTOCOMMIT`` only when that status differs
from what was asked for, so it sent nothing: writes succeeded and were rolled back when their
connection closed. ``mysql_autocommit_off_server`` is such a server, off from its start and used
for nothing else; ``mysql_server`` (on) is the control. Committed rows are read over another
session, once the client's own is gone.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Generator
from decimal import Decimal
from typing import Any

import pytest

pytest.importorskip("asyncmy")

import asyncmy.connection
from asyncmy.constants import FIELD_TYPE
from asyncmy.converters import conversions  # pyright: ignore[reportUnknownVariableType]

import pyfect as fx
from pyfect import redacted, testing
from pyfect.sql import mysql
from pyfect.sql.error import ConnectionError, SqlError, SqlSyntaxError

from ._interrupt_on_server import gone_soon, interrupted_and_gone, until_running
from ._mysql import MysqlServer, query_now

type Body = Callable[[mysql.MysqlClientService], Generator[Any, Any, Any]]

_OFF = "SET SESSION autocommit = 0"
_ON = "SET SESSION autocommit = 1"
_UNRELATED = "SET time_zone = '+00:00'"


@pytest.fixture(params=["default_off", "default_on"])
def either_server(request: pytest.FixtureRequest) -> MysqlServer:
    off = request.param == "default_off"
    server: MysqlServer = request.getfixturevalue(
        "mysql_autocommit_off_server" if off else "mysql_server"
    )
    assert query_now("SELECT @@GLOBAL.autocommit", on=server) == [("0" if off else "1",)]
    return server


def _config(server: MysqlServer, **options: Any) -> mysql.MysqlClientConfig:
    return mysql.MysqlClientConfig(
        host=server.host,
        port=server.port,
        database="test",
        username="test",
        password=redacted.make("test"),
        max_connections=1,
        connect_options=options,
    )


def _with_client(config: mysql.MysqlClientConfig, body: Body) -> fx.Effect[Any, Any]:
    def run():
        sql = yield from mysql.MysqlClient()
        return (yield from body(sql))

    return fx.scoped(fx.gen(run)).pipe(fx.provide(mysql.layer(config)))


def _committed(
    server: MysqlServer, config: mysql.MysqlClientConfig, write: Callable[[Any, str], Any]
) -> Generator[Any, Any, list[tuple[Any, ...]]]:
    """The rows another session sees once the client that ran ``write`` has closed and its
    session has left the server."""
    table = f"autocommit_{uuid.uuid4().hex}"
    create = f"CREATE TABLE {table} (id INT PRIMARY KEY)"
    yield from fx.blocking(lambda: query_now(create, on=server))

    def body(sql: mysql.MysqlClientService):
        rows = yield from sql("SELECT CONNECTION_ID() AS id")
        yield from write(sql, table)
        return rows[0]["id"]

    thread = yield from _with_client(config, body)
    session = f"SELECT id FROM performance_schema.processlist WHERE id = {thread}"
    yield from gone_soon(lambda: query_now(session, root=True, on=server))
    rows = yield from fx.blocking(
        lambda: query_now(f"SELECT id FROM {table} ORDER BY id", on=server)
    )
    yield from fx.blocking(lambda: query_now(f"DROP TABLE {table}", on=server))
    return rows


def _plain(sql: mysql.MysqlClientService, table: str) -> Generator[Any, Any]:
    yield from sql.unsafe(f"INSERT INTO {table} VALUES (1)").unprepared


def _prepared(sql: mysql.MysqlClientService, table: str) -> Generator[Any, Any]:
    yield from sql.unsafe(f"INSERT INTO {table} VALUES (?)", [1])


def _after_transaction(sql: mysql.MysqlClientService, table: str) -> Generator[Any, Any]:
    yield from sql.with_transaction(sql.unsafe(f"INSERT INTO {table} VALUES (1)"))
    yield from sql.unsafe(f"INSERT INTO {table} VALUES (2)").unprepared


_WRITES = {
    "plain": (_plain, [("1",)]),
    "prepared": (_prepared, [("1",)]),
    "after_transaction": (_after_transaction, [("1",), ("2",)]),
}


@pytest.mark.parametrize("init", [None, _UNRELATED], ids=["no_init", "unrelated_init"])
@pytest.mark.parametrize("write", _WRITES)
@testing.live
def test_a_successful_write_is_committed(either_server: MysqlServer, write: str, init: str | None):
    run, expected = _WRITES[write]
    options = {} if init is None else {"init_command": init}
    rows = yield from _committed(either_server, _config(either_server, **options), run)
    assert rows == expected


@testing.live
def test_a_client_made_from_a_url_commits_its_writes(either_server: MysqlServer):
    config = mysql.MysqlClientConfig(url=either_server.url, max_connections=1)
    assert (yield from _committed(either_server, config, _plain)) == [("1",)]


def _session_autocommit(
    server: MysqlServer, **options: Any
) -> Generator[Any, Any, tuple[object, object]]:
    def body(sql: mysql.MysqlClientService):
        rows = yield from sql("SELECT @@SESSION.autocommit AS value, @@SESSION.time_zone AS zone")
        value: Any = rows[0]["value"]
        return int(value), rows[0]["zone"]  # text with ``conv={}``

    return (yield from _with_client(_config(server, **options), body))


# (options, autocommit on a default-off server, on a default-on server)
_CASES: dict[str, tuple[dict[str, Any], int, int]] = {
    "default": ({}, 1, 1),
    "true": ({"autocommit": True}, 1, 1),
    "false": ({"autocommit": False}, 0, 0),
    "none": ({"autocommit": None}, 0, 1),
    "init_unrelated": ({"init_command": _UNRELATED}, 1, 1),
    "init_on": ({"init_command": _ON}, 1, 1),
    "init_off": ({"init_command": _OFF}, 0, 1),
    "init_several_off": ({"init_command": f"{_UNRELATED}; {_OFF}"}, 0, 1),
    "init_off_then_on": ({"init_command": f"{_OFF}; {_ON}"}, 1, 1),
    "init_server_default": ({"init_command": "SET SESSION autocommit = DEFAULT"}, 0, 1),
    "false_init_on": ({"autocommit": False, "init_command": _ON}, 0, 0),
    "false_init_unrelated": ({"autocommit": False, "init_command": _UNRELATED}, 0, 0),
    "none_init_on": ({"autocommit": None, "init_command": _ON}, 1, 1),
    "none_init_off": ({"autocommit": None, "init_command": _OFF}, 0, 0),
    "sql_mode": ({"sql_mode": "'ANSI_QUOTES'"}, 1, 1),
    "no_conversions": ({"conv": {}}, 1, 1),
}


@pytest.mark.parametrize("case", _CASES)
@testing.live
def test_the_session_ends_with_this_autocommit(either_server: MysqlServer, case: str):
    """An ``init_command`` that turns autocommit off keeps it off only where the session
    started with it off, as before the check."""
    options, default_off, default_on = _CASES[case]
    default = yield from fx.blocking(
        lambda: query_now("SELECT @@GLOBAL.autocommit", on=either_server)
    )
    value, zone = yield from _session_autocommit(either_server, **options)
    assert value == (default_off if default == [("0",)] else default_on)
    if _UNRELATED in str(options.get("init_command")):
        assert zone == "+00:00"


@pytest.mark.parametrize("autocommit", [True, False, None])
@testing.live
def test_what_init_command_writes_is_committed(either_server: MysqlServer, autocommit: bool | None):
    """asyncmy commits after ``init_command``, and so does the driver, which runs it now."""
    table = f"autocommit_{uuid.uuid4().hex}"
    create = f"CREATE TABLE {table} (id INT PRIMARY KEY)"
    yield from fx.blocking(lambda: query_now(create, on=either_server))
    init = f"INSERT INTO {table} VALUES (1)"
    yield from _connecting(_config(either_server, autocommit=autocommit, init_command=init))
    rows = yield from fx.blocking(lambda: query_now(f"SELECT id FROM {table}", on=either_server))
    yield from fx.blocking(lambda: query_now(f"DROP TABLE {table}", on=either_server))
    assert rows == [("1",)]


@pytest.mark.parametrize("ending", ["SELEKT 1", "ROLLBACK"], ids=["fails", "rolls_back"])
@testing.live
def test_an_earlier_write_of_init_command_stays(either_server: MysqlServer, ending: str):
    """Where the session starts with autocommit off, it is on before ``init_command`` runs, so
    each of its writes commits by itself, as where it starts with it on."""
    table = f"autocommit_{uuid.uuid4().hex}"
    create = f"CREATE TABLE {table} (id INT PRIMARY KEY)"
    yield from fx.blocking(lambda: query_now(create, on=either_server))
    init = f"INSERT INTO {table} VALUES (1); {ending}"
    connected = yield from _connecting(_config(either_server, init_command=init)).exit()
    assert isinstance(connected, fx.Success) == (ending == "ROLLBACK")
    rows = yield from fx.blocking(lambda: query_now(f"SELECT id FROM {table}", on=either_server))
    yield from fx.blocking(lambda: query_now(f"DROP TABLE {table}", on=either_server))
    assert rows == [("1",)]


def _odd(_value: object) -> object:
    return "odd"


@pytest.mark.parametrize(
    ("decode", "decoded"),
    [(str, "1"), (Decimal, Decimal(1)), (_odd, "odd")],
    ids=["str", "decimal", "odd"],
)
@testing.live
def test_the_apps_integer_decoder_is_used_only_for_its_own_statements(
    either_server: MysqlServer, decode: Callable[[Any], object], decoded: object
):
    def body(sql: mysql.MysqlClientService):
        text = (
            "SELECT @@SESSION.autocommit AS value, IF(@@SESSION.autocommit, 'on', 'off') AS state"
        )
        return (yield from sql.unsafe(text).unprepared)

    conv: dict[Any, Any] = {**conversions, FIELD_TYPE.LONGLONG: decode}
    rows = yield from _with_client(_config(either_server, conv=conv), body)
    assert rows == [{"value": decoded, "state": "on"}]


@testing.live
def test_an_interrupted_statement_is_killed_with_an_init_command(either_server: MysqlServer):
    """The connection that sends ``KILL QUERY`` is opened as before, ``init_command`` too."""
    marker = f"killed_{uuid.uuid4().hex}"
    running = (
        "SELECT id FROM performance_schema.processlist "
        f"WHERE info LIKE '%AS {marker}%' AND info NOT LIKE '%processlist%'"
    )

    def body(sql: mysql.MysqlClientService):
        before = yield from sql("SELECT CONNECTION_ID() AS id")
        yield from interrupted_and_gone(
            sql.unsafe(f"SELECT SLEEP(30) AS {marker}"),
            lambda: query_now(running, root=True, on=either_server),
        )
        assert (yield from sql("SELECT CONNECTION_ID() AS id")) == before

    yield from _with_client(_config(either_server, init_command=_UNRELATED), body)


# --- a connection that cannot be set up ----------------------------------------


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every asyncmy connection that begins to connect from now on."""
    connections: list[Any] = []
    connection_type: Any = asyncmy.connection.Connection
    connect = connection_type.connect

    async def recording(self: Any) -> Any:
        connections.append(self)
        return await connect(self)

    monkeypatch.setattr(connection_type, "connect", recording)
    return connections


def _connecting(config: mysql.MysqlClientConfig) -> fx.Effect[Any, Any]:
    def body(sql: mysql.MysqlClientService):
        yield from sql("SELECT 1")

    return _with_client(config, body)


def _fails(config: mysql.MysqlClientConfig) -> Generator[Any, Any, SqlError]:
    return (yield from _connecting(config).flip())


def _left_the_server(server: MysqlServer, opened: list[Any]) -> Generator[Any, Any]:
    """The one connection opened is closed, as the server sees it: what asyncmy's ``connected``
    says after ``close`` depends on its version. ``opened`` still holds the connection, so it
    was not the garbage collector that closed it."""
    (connection,) = opened
    thread = f"SELECT id FROM performance_schema.processlist WHERE id = {connection.thread_id():d}"
    yield from gone_soon(lambda: query_now(thread, root=True, on=server))


@pytest.mark.parametrize("autocommit", [True, False])
@testing.live
def test_a_connection_whose_setting_did_not_take_is_never_used(
    mysql_autocommit_off_server: MysqlServer,
    mysql_server: MysqlServer,
    opened: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    autocommit: bool,
):
    """The server (or a proxy before it) accepts ``SET autocommit`` and keeps the old value."""
    connection: Any = asyncmy.connection.Connection
    query = connection.query

    async def ignoring_set(self: Any, sql: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(sql).upper()
        ignored = text.startswith("SET") and "AUTOCOMMIT" in text
        return await query(self, "DO 0" if ignored else sql, *args, **kwargs)

    monkeypatch.setattr(connection, "query", ignoring_set)
    server = mysql_autocommit_off_server if autocommit else mysql_server
    error = yield from _fails(_config(server, autocommit=autocommit))
    assert isinstance(error.reason, ConnectionError)
    assert error.reason.message == "MysqlClient: Failed to connect"
    assert "autocommit" in str(error.reason.cause)
    yield from _left_the_server(server, opened)


@testing.live
def test_a_failed_init_command_closes_its_connection(either_server: MysqlServer, opened: list[Any]):
    error = yield from _fails(_config(either_server, init_command="SELEKT 1"))
    assert isinstance(error.reason, SqlSyntaxError)
    yield from _left_the_server(either_server, opened)


@testing.live
def test_a_later_statement_of_init_command_that_fails_fails_the_connection(
    either_server: MysqlServer, opened: list[Any]
):
    error = yield from _fails(_config(either_server, init_command=f"{_UNRELATED}; SELEKT 1"))
    assert isinstance(error.reason, SqlSyntaxError)
    yield from _left_the_server(either_server, opened)


@testing.live
def test_an_interrupt_during_setup_closes_the_connection(
    either_server: MysqlServer, opened: list[Any]
):
    marker = f"setup_{uuid.uuid4().hex}"
    running = (
        "SELECT id FROM performance_schema.processlist "
        f"WHERE info LIKE '%AS {marker}%' AND info NOT LIKE '%processlist%'"
    )
    config = _config(either_server, init_command=f"SELECT SLEEP(2) AS {marker}")
    fiber = yield from _connecting(config).fork()
    yield from until_running(lambda: query_now(running, root=True, on=either_server))
    yield from fiber.interrupt()
    assert [connection.connected for connection in opened] == [False]


def _is_check(sql: object) -> bool:
    text = str(sql)
    return text.startswith("SELECT") and "@@SESSION.autocommit" in text


@pytest.mark.parametrize(
    "answer",
    [
        "SELECT 'ON'",
        "SELECT 2",
        "SELECT NULL",
        "SELECT 1, 1",
        "SELECT 1 UNION ALL SELECT 1",
        "SELECT 1 FROM DUAL WHERE FALSE",
        "DO 0",
    ],
)
@testing.live
def test_an_unclear_answer_to_the_check_fails_the_connection(
    either_server: MysqlServer,
    opened: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
):
    connection: Any = asyncmy.connection.Connection
    query = connection.query

    async def answering(self: Any, sql: Any, *args: Any, **kwargs: Any) -> Any:
        return await query(self, answer if _is_check(sql) else sql, *args, **kwargs)

    monkeypatch.setattr(connection, "query", answering)
    error = yield from _fails(_config(either_server))
    assert isinstance(error.reason, ConnectionError)
    yield from _left_the_server(either_server, opened)


@testing.live
def test_a_check_the_server_refuses_fails_the_connection(
    either_server: MysqlServer, opened: list[Any], monkeypatch: pytest.MonkeyPatch
):
    connection: Any = asyncmy.connection.Connection
    query = connection.query

    async def refusing(self: Any, sql: Any, *args: Any, **kwargs: Any) -> Any:
        return await query(self, "SELEKT 1" if _is_check(sql) else sql, *args, **kwargs)

    monkeypatch.setattr(connection, "query", refusing)
    error = yield from _fails(_config(either_server))
    assert isinstance(error.reason, SqlSyntaxError)
    yield from _left_the_server(either_server, opened)


@pytest.mark.parametrize("step", [1, 2], ids=["first_check", "read_back"])
@testing.live
def test_an_interrupt_between_setup_statements_closes_the_connection(
    mysql_autocommit_off_server: MysqlServer, monkeypatch: pytest.MonkeyPatch, step: int
):
    """asyncmy closes a connection whose read is cancelled. The driver closes one cancelled
    between reads, and nothing more is sent on it. The client is interrupted: its pool opens
    connections in fibers of its own, which only closing the pool interrupts."""
    connection: Any = asyncmy.connection.Connection
    query = connection.query
    checks: list[Any] = []
    held: list[Any] = []
    sent_after: list[object] = []

    async def holding(self: Any, sql: Any, *args: Any, **kwargs: Any) -> Any:
        if held:
            sent_after.append(sql)
        elif _is_check(sql):
            checks.append(self)
            if len(checks) == step:
                held.append(self)
                await asyncio.get_running_loop().create_future()
        return await query(self, sql, *args, **kwargs)

    monkeypatch.setattr(connection, "query", holding)
    fiber = yield from _connecting(_config(mysql_autocommit_off_server)).fork()
    yield from until_running(lambda: held)
    yield from fiber.interrupt()
    yield from _left_the_server(mysql_autocommit_off_server, held)
    assert sent_after == []
