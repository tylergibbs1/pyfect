"""How the MCP HTTP endpoint answers a session it doesn't have, the same for a single message
and a batch (Effect #10941), and the statuses that change leaves alone.

MCP 2025-03-26, the only revision with batches, has a server answer "requests containing that
session ID" with 404 once the session ended (basic/transports, Session Management, 3): that
is what tells a client to start a new one.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_server as M
from pyfect.http import request as R
from pyfect.http.client import HttpClientService
from pyfect.http.response import HttpClientResponse

from ._mcp import CLIENT_INFO, Json, in_memory_http

URL = "http://localhost/mcp"
PING: Json = {"jsonrpc": "2.0", "id": 4, "method": "ping"}
NOTIFICATION: Json = {"jsonrpc": "2.0", "method": "notifications/initialized"}
STATEFUL = (P.v2024_11_05, P.v2025_03_26, P.v2025_06_18, P.v2025_11_25)

type Http = HttpClientService[Any, Any]


def _initialize(version: str) -> Json:
    params = {"protocolVersion": version, "capabilities": {}, "clientInfo": CLIENT_INFO}
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}


def _http(*protocols: P.AnyProtocolAdapter, **options: Any) -> fx.Effect[Http, Any, Any]:
    return in_memory_http(
        M.layer_http(name="test", version="1.0.0", path="/mcp", protocols=protocols, **options)
    )


def _post(http: Http, body: object, headers: dict[str, str]) -> fx.Effect[HttpClientResponse, Any]:
    text = body if isinstance(body, str) else json.dumps(body)
    sent = {"accept": "application/json, text/event-stream", **headers}
    return http.execute(R.post(URL).set_headers(sent).body_text(text, "application/json"))


def _open(http: Http, version: str) -> fx.Effect[str, Any]:
    return _post(http, _initialize(version), {}).map(lambda r: r.headers["mcp-session-id"])


def _assert_not_found(response: HttpClientResponse) -> fx.Effect[None, Any]:
    """One error for an ended session and one that never was, with nothing about it."""

    def check(text: str) -> None:
        assert response.status == 404
        assert json.loads(text)["error"] == {
            "code": -32600,
            "message": "Unknown or expired MCP-Session-Id; send initialize without an "
            "MCP-Session-Id header to start a new session",
        }

    return response.text.map(check)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("message", [PING, NOTIFICATION], ids=["request", "notification"])
@pytest.mark.parametrize("version", [None, "2025-03-26"])
@testing.effect
def test_an_unknown_session_is_not_found(version: str | None, message: Json, batch: bool):
    http = yield from _http(*STATEFUL)
    headers = {"mcp-session-id": "unknown"}
    if version is not None:
        headers["mcp-protocol-version"] = version
    response = yield from _post(http, [message] if batch else message, headers)
    yield from _assert_not_found(response)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("how", ["deleted", "expired"])
@testing.effect
def test_an_ended_session_is_not_found(how: str, batch: bool):
    http = yield from _http(
        P.v2025_03_26, allow_session_termination=True, session_idle_timeout="10 seconds"
    )
    session = {"mcp-session-id": (yield from _open(http, "2025-03-26"))}
    if how == "deleted":
        yield from http.execute(R.delete(URL).set_headers(session))
    else:
        yield from testing.adjust("11 seconds")
    response = yield from _post(http, [PING] if batch else PING, session)
    yield from _assert_not_found(response)


STATELESS_PING: Json = {
    **PING,
    "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}},
}


@pytest.mark.parametrize("session", ["unknown", "ended"])
@pytest.mark.parametrize(
    ("body", "version"),
    [
        ([_initialize("2025-03-26")], None),
        ([PING], "9999-01-01"),
        ([STATELESS_PING], None),
        ([PING], "2024-11-05"),
        ([PING], "2025-06-18"),
        ([PING], "2025-11-25"),
        ([PING], "2026-07-28"),
        ([PING, {"jsonrpc": "2.0"}], None),
        ([], None),
    ],
    ids=[
        "initialize",
        "unsupported version",
        "request metadata",
        "2024-11-05",
        "2025-06-18",
        "2025-11-25",
        "stateless version",
        "invalid message",
        "empty",
    ],
)
@testing.effect
def test_a_batch_with_another_problem_is_still_a_400(
    body: list[Json], version: str | None, session: str
):
    """A guard: Effect looks the session up first and answers all but the empty one 404,
    which waits for 0.8.0."""
    http = yield from _http(P.v2026_07_28, *STATEFUL, allow_session_termination=True)
    headers = {"mcp-session-id": session}
    if session == "ended":
        headers["mcp-session-id"] = yield from _open(http, "2025-03-26")
        yield from http.execute(R.delete(URL).set_headers(headers))
    if version is not None:
        headers["mcp-protocol-version"] = version
    assert (yield from _post(http, body, headers)).status == 400


@pytest.mark.parametrize("protocol", [p for p in STATEFUL if not p.accepts_batches])
@testing.effect
def test_a_server_without_batches_still_refuses_one(protocol: P.AnyProtocolAdapter):
    """A guard, with no version header to say which revision the batch is for."""
    http = yield from _http(protocol)
    assert (yield from _post(http, [PING], {"mcp-session-id": "unknown"})).status == 400


@pytest.mark.parametrize("version", ["2025-03-26", "2025-11-25"])
@testing.effect
def test_a_batch_tells_no_more_about_a_session_than_a_message(version: str):
    """A guard. Sessions have no user: the id, a random UUID, is all a client needs, and a
    single message already shows whether another client's session is live."""
    http = yield from _http(*STATEFUL)
    other = yield from _open(http, version)
    yield from _open(http, version)
    live = yield from _post(http, PING, {"mcp-session-id": other})
    unknown = yield from _post(http, PING, {"mcp-session-id": "unknown"})
    assert (live.status, unknown.status) == (200, 404)
    batch = yield from _post(http, [PING], {"mcp-session-id": "unknown"})
    assert batch.status == unknown.status
    refused = {"mcp-protocol-version": "9999-01-01"}
    answers: list[tuple[int, str]] = []
    for id in (other, "unknown"):
        response = yield from _post(http, [PING], {"mcp-session-id": id, **refused})
        answers.append((response.status, (yield from response.text)))
    assert answers[0] == answers[1]


@testing.effect
def test_other_batch_statuses_stay():
    """A guard: it passes before #10941 too."""
    old, new = "2025-03-26", "2025-11-25"
    http = yield from _http(P.v2026_07_28, P.v2025_11_25, P.v2025_03_26)
    batches = {"mcp-session-id": (yield from _open(http, old)), "mcp-protocol-version": old}
    singles = {"mcp-session-id": (yield from _open(http, new)), "mcp-protocol-version": new}
    unknown = {"mcp-session-id": "unknown"}
    stateless = {"mcp-protocol-version": "2026-07-28"}
    cases: list[tuple[str, object, dict[str, str], int]] = [
        ("served", [PING], batches, 200),
        ("notifications only", [NOTIFICATION], batches, 202),
        ("no session", [PING], {}, 400),
        ("empty", [], batches, 400),
        ("empty, unknown session", [], unknown, 400),
        ("malformed", "[", batches, 200),
        ("malformed, unknown session", "[", unknown, 404),
        ("revision without batches", [PING], singles, 400),
        ("initialize", [_initialize(old)], batches, 400),
        ("initialize, no session", [_initialize(old)], {}, 400),
        ("unsupported version", [PING], {**batches, "mcp-protocol-version": "9999-01-01"}, 400),
        ("stateless version", [PING], {**batches, **stateless}, 400),
        ("stateless version, unknown session", [PING], {**unknown, **stateless}, 400),
        ("origin", [PING], {**batches, "origin": "https://attacker.example"}, 403),
        ("origin, unknown session", [PING], {**unknown, "origin": "https://a.example"}, 403),
        ("accept", [PING], {**batches, "accept": "application/json"}, 406),
        ("accept, unknown session", [PING], {**unknown, "accept": "application/json"}, 406),
    ]
    found = {}
    for name, body, headers, _ in cases:
        found[name] = (yield from _post(http, body, headers)).status
    assert found == {name: status for name, _, _, status in cases}


@testing.effect
def test_a_stateless_only_server_still_refuses_the_batch():
    """A guard: 2026-07-28 has no sessions and ignores the header, so there is none to lack."""
    http = yield from _http(P.v2026_07_28)
    assert (yield from _post(http, [PING], {"mcp-session-id": "unknown"})).status == 400
