"""MCP Streamable HTTP sessions are bounded: by count, by idle time, and by
the size of the message that opens them. Any Origin-less peer can open a
session, so none of these may grow without limit. Effect's tests of the count are in
``oracle/test_mcp_server.py``."""

from __future__ import annotations

import inspect
import json
from typing import Any

import pyfect as fx
from pyfect import layer, testing
from pyfect import schema as S
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_server as M
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K
from pyfect.duration import millis
from pyfect.errors import IllegalArgumentError
from pyfect.http import request as R
from pyfect.http.client import HttpClientService
from pyfect.http.response import HttpClientResponse
from pyfect.result import Err

URL = "http://localhost/mcp"
CLIENT_INFO = {"name": "client", "version": "1"}


def _initialize(**extra: object) -> dict[str, Any]:
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": CLIENT_INFO}
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {**params, **extra}}


def _http(**options: Any) -> fx.Effect[HttpClientService[Any, Any], Any, Any]:
    from pyfect.http.router import in_memory_client

    app = M.layer_http(name="t", version="1", path="/mcp", protocols=(P.v2025_11_25,), **options)
    return in_memory_client(app)


def _post(
    http: HttpClientService[Any, Any], body: object, session: str | None = None
) -> fx.Effect[HttpClientResponse, Any]:
    headers = {"accept": "application/json, text/event-stream"}
    if session is not None:
        headers |= {"mcp-session-id": session, "mcp-protocol-version": "2025-11-25"}
    request = R.post(URL).set_headers(headers).body_text(json.dumps(body), "application/json")
    return http.execute(request)


def _ping(http: HttpClientService[Any, Any], session: str) -> fx.Effect[HttpClientResponse, Any]:
    return _post(http, {"jsonrpc": "2.0", "id": 2, "method": "ping"}, session)


def _open(http: HttpClientService[Any, Any]) -> fx.Effect[str, Any]:
    return _post(http, _initialize()).map(lambda response: response.headers["mcp-session-id"])


def test_sessions_are_capped_by_default():
    assert inspect.signature(M.layer_http).parameters["max_sessions"].default == 10_000


@testing.effect
def test_a_refused_message_does_not_renew_its_session():
    """Effect counts only the POSTs it admits as a use of their session."""
    http = yield from _http(max_sessions=2)
    first = yield from _open(http)
    second = yield from _open(http)
    assert (yield from _post(http, {"jsonrpc": "1.0"}, first)).status == 200  # Invalid Request
    yield from _open(http)
    assert (yield from _ping(http, first)).status == 404
    assert (yield from _ping(http, second)).status == 200


@testing.effect
def test_idle_sessions_expire():
    http = yield from _http(max_sessions=1)
    session = (yield from _post(http, _initialize())).headers["mcp-session-id"]
    yield from testing.adjust(millis(1_740_000))
    assert (yield from _ping(http, session)).status == 200
    yield from testing.adjust(millis(1_740_000))
    assert (yield from _ping(http, session)).status == 200  # each request renews it
    yield from testing.adjust(fx.duration.seconds(30 * 60 + 1))
    assert (yield from _ping(http, session)).status == 404
    # Its slot is free again.
    assert (yield from _post(http, _initialize())).status == 200


@testing.effect
def test_expired_sessions_free_their_slots_for_new_ones():
    http = yield from _http(max_sessions=2, session_idle_timeout="10 seconds")
    first = yield from _open(http)
    yield from testing.adjust("6 seconds")
    second = yield from _open(http)
    yield from testing.adjust("6 seconds")
    yield from _open(http)
    assert (yield from _ping(http, first)).status == 404
    assert (yield from _ping(http, second)).status == 200


@testing.effect
def test_a_session_is_idle_from_the_end_of_its_last_response():
    """A call that outlasts the timeout neither ends its session nor leaves it expired."""
    release = fx.Deferred[None]()
    slow = T.make("Slow", success=S.String)
    kit = K.make(slow)
    tools = M.toolkit(kit).pipe(
        layer.provide(kit.to_layer(slow.handler(lambda _, __: release.wait().as_("done"))))
    )
    http = yield from _http(session_idle_timeout="10 seconds", registrations=tools)
    session = yield from _open(http)
    call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "Slow"}}
    pending = yield from _post(http, call, session).fork()
    yield from testing.adjust("11 seconds")
    yield from _open(http)
    yield from release.succeed(None)
    assert (yield from pending.join()).status == 200
    assert (yield from _ping(http, session)).status == 200


@testing.effect
def test_message_size_is_bounded_by_default():
    http = yield from _http()
    big = yield from _post(http, _initialize(pad="A" * (4 * 1024 * 1024)))
    assert big.status == 413
    small = yield from _post(http, _initialize(pad="A" * 1024))
    assert small.status == 200


@testing.effect
def test_message_size_is_configurable():
    http = yield from _http(max_message_bytes=2048)
    assert (yield from _post(http, _initialize(pad="A" * 4096))).status == 413
    assert (yield from _post(http, _initialize(pad="A" * 512))).status == 200


@testing.effect
def test_limits_are_validated():
    for options in (
        {"max_sessions": 0},
        {"max_sessions": True},
        {"max_sessions": "none"},
        {"session_idle_timeout": 0},
        {"session_idle_timeout": float("nan")},
        {"max_message_bytes": 0},
    ):
        result = yield from _http(**options).result()
        assert isinstance(result, Err), options
        assert isinstance(result.error, IllegalArgumentError), options


@testing.effect
def test_initialize_is_bounded_more_tightly_than_other_messages():
    http = yield from _http()
    assert (yield from _post(http, _initialize(pad="A" * (65 * 1024)))).status == 413
    assert (yield from _post(http, _initialize(pad="A" * (60 * 1024)))).status == 200


@testing.effect
def test_initialize_limit_is_configurable():
    http = yield from _http(max_initialize_bytes="1 MiB")
    assert (yield from _post(http, _initialize(pad="A" * (512 * 1024)))).status == 200
    result = yield from _http(max_initialize_bytes=0).result()
    assert isinstance(result, Err)
    assert isinstance(result.error, IllegalArgumentError)


@testing.effect
def test_a_session_keeps_only_the_decoded_initialize_fields():
    """Parsed JSON is far larger than its text, so keeping the whole message
    would let one small request pin many times its size for the session's life."""
    import gc
    import tracemalloc

    http = yield from _http(max_initialize_bytes="4 MiB")
    body = json.dumps(_initialize(pad=[list[int]() for _ in range(300_000)]), separators=(",", ":"))
    request = (
        R.post(URL)
        .set_headers({"accept": "application/json, text/event-stream"})
        .body_text(body, "application/json")
    )
    tracemalloc.start()
    try:
        gc.collect()
        before = tracemalloc.get_traced_memory()[0]
        response = yield from http.execute(request)
        yield from response.text
        gc.collect()
        retained = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert response.status == 200
    assert retained < len(body), (retained, len(body))
