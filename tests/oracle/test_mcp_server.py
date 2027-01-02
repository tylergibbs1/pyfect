"""Ports of Effect's ``test/ai/McpServer/McpServer.test.ts``.

Each test's docstring is the Effect test title (with its ``describe``).
Stdio tests run the server over an in-memory stdio (``stdio_harness``);
HTTP tests send raw requests to ``McpServer.layer_http`` through
``router.in_memory_client``, reading event streams as they arrive;
direct-service tests call ``McpServerService`` with a ``McpServerClient``
provided.

Omitted, with the reason:

- ``should release request metadata when HTTP requests complete without
  server notifications``: a Python dict takes no weak reference; a stateless
  POST's connection is never registered, so nothing keeps it.

Ported elsewhere: the custom-transport titles (``McpServer.layer`` over an
``RpcServer.Protocol``) and ``drops server notifications from buffered
JSON-RPC responses`` in test_mcp_rpc_protocol.py; resource subscriptions,
their backlogs, list-change scheduling, ``allowSubscriptions`` and the
mixed-protocol isolation title in test_mcp_conformance_subscriptions.py;
``layerHttpRequestScoped`` in test_mcp_request_scoped.py; the direct-service
and ``registerToolkit`` titles (strict mode, identified schemas, failure modes,
registration context) in test_mcp_server_registrations.py; POST and DELETE protocol-version checks
and legacy batches in test_mcp_http_admission.py; HTTP batch SSE framing in
test_mcp_batch_cancellation.py.
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Callable
from typing import Any, Never, TypedDict, cast

import pytest

import pyfect as fx
from pyfect import layer, sink, stdio, stream, testing
from pyfect import schema as S
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_schema as MS
from pyfect.ai import mcp_server as M
from pyfect.ai import mcp_test
from pyfect.ai import prompt as Pr
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K
from pyfect.ai._mcp.core import PromptEntry, ToolEntry
from pyfect.context import Context
from pyfect.deferred import Deferred
from pyfect.errors import Done, IllegalArgumentError
from pyfect.http import http_effect, router, url
from pyfect.http import request as R
from pyfect.http.client import HttpClientService
from pyfect.http.response import HttpClientResponse
from pyfect.http.server_request import ServerRequest
from pyfect.http.server_response import HttpServerResponse
from pyfect.platform_error import PlatformError, system_error
from pyfect.queue import Queue
from pyfect.run import default_teardown
from pyfect.scope import Scope

from ._mcp import CLIENT_INFO, in_memory_http, stdio_harness
from ._mcp_http import (
    Json,
    assert_rejection,
    http_harness,
    initialize_session,
    read_message,
    server_layer,
    sse_reader,
)

ALL = [P.v2026_07_28, P.v2025_11_25, P.v2025_06_18, P.v2025_03_26, P.v2024_11_05]


def _direct_client(protocol_version: str = "2025-06-18") -> MS.ServerClient:
    return MS.ServerClient(
        client_id=0,
        protocol_version=protocol_version,
        client_capabilities={},
        client_info=None,
        initialize_payload={},
        get_client=fx.die(RuntimeError("no reverse client")),
    )


def _direct[A, E](effect: fx.Effect[A, E, MS.McpServerClient]) -> fx.Effect[A, E]:
    return effect.pipe(fx.provide_service(MS.McpServerClient, _direct_client()))


# --- stdio ---------------------------------------------------------------------------------


LEGACY = [P.v2024_11_05, P.v2025_03_26, P.v2025_06_18, P.v2025_11_25]
PING_CASES = [
    (protocol, protocols)
    for protocol in LEGACY
    for protocols in ((protocol,), (P.v2026_07_28, protocol), (protocol, P.v2026_07_28))
]


@pytest.mark.parametrize(
    ("protocol", "protocols"),
    PING_CASES,
    ids=[",".join(p.protocol_version for p in ps) for _, ps in PING_CASES],
)
@testing.effect
def test_answers_stdio_pings_throughout_initialization(
    protocol: P.AnyProtocolAdapter, protocols: tuple[P.AnyProtocolAdapter, ...]
):
    """McpServer / answers stdio pings throughout initialization with <protocols>"""
    harness = yield from stdio_harness(protocol, protocols)
    assert (yield from harness.send_request("ping", None, 0)) == {
        "jsonrpc": "2.0",
        "id": 0,
        "result": {},
    }
    assert "error" in (yield from harness.send_request("tools/list"))
    initialized = yield from harness.send_request(
        "initialize",
        {
            "protocolVersion": protocol.protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "ping-client", "version": "1.0.0"},
        },
    )
    assert initialized["result"]["protocolVersion"] == protocol.protocol_version
    before = yield from harness.send_request("ping", {}, "before-initialized")
    assert before == {"jsonrpc": "2.0", "id": "before-initialized", "result": {}}
    yield from harness.send_notification("notifications/initialized")
    after = yield from harness.send_request("ping", None, "after-initialized")
    assert after == {"jsonrpc": "2.0", "id": "after-initialized", "result": {}}


@testing.effect
def test_does_not_route_explicitly_stateless_pings_to_a_stateful_adapter():
    """McpServer / does not route explicitly stateless pings to a stateful adapter"""
    harness = yield from stdio_harness(P.v2026_07_28, [P.v2026_07_28, P.v2025_11_25])
    reply = yield from harness.send_request("ping")
    assert reply["error"]["code"] == -32601


@testing.effect
def test_returns_from_completion_notification_when_the_target_is_absent():
    """McpServer / should return from completion notification when the target client is absent"""
    harness = yield from stdio_harness(P.v2025_11_25)
    yield from harness.server.notify_elicitation_complete(999, "elicitation-1")


@testing.effect
def test_initialize_negotiates_and_lists_tools_over_stdio():
    """Not an Effect title: initialize over stdio, then list a toolkit's tools."""
    harness = yield from stdio_harness(
        P.v2025_11_25, None, M.register_toolkit(_toolkit).pipe(fx.provide(_handlers))
    )
    reply = yield from harness.initialize()
    assert reply["result"]["protocolVersion"] == "2025-11-25"
    assert reply["result"]["serverInfo"]["name"] == "test-server"
    listed = yield from harness.send_request("tools/list", {})
    assert [t["name"] for t in listed["result"]["tools"]] == [
        "Structured",
        "Untyped",
        "PublicFailure",
        "StructuredFailure",
        "Defect",
    ]


@testing.effect
def test_rejects_requests_before_initialize():
    """Not an Effect title: a request before initialize is an invalid request."""
    harness = yield from stdio_harness(P.v2025_11_25)
    reply = yield from harness.send_request("tools/list", {})
    assert reply["error"]["code"] == -32600
    assert reply["error"]["message"] == "Server not initialized"


@testing.effect
def test_answers_parse_errors_over_stdio():
    """Not an Effect title: a malformed stdio line is answered with a parse error."""
    harness = yield from stdio_harness(P.v2025_11_25)
    yield from harness.send_raw("{not json")
    reply = yield from harness.receive()
    assert reply["error"]["code"] == -32700


@testing.effect
def test_selects_june_when_an_unsupported_version_is_offered():
    """McpServer / protocol selection / should select June when an unsupported version is offered"""
    harness = yield from stdio_harness(P.v2025_06_18, [P.v2025_06_18, P.v2025_03_26])
    reply = yield from harness.send_request(
        "initialize",
        {"protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": CLIENT_INFO},
    )
    assert reply["result"]["protocolVersion"] == "2025-06-18"


# --- toolkit -------------------------------------------------------------------------------


class Answer(TypedDict):
    answer: str


Structured = (
    T.make("Structured", success=S.Struct(Answer))
    .annotate(T.Readonly, True)
    .annotate(T.Destructive, True)
)
Untyped = T.make("Untyped").annotate(T.Readonly, True)


class Busy(TypedDict):
    reason: str
    retryAfter: str


PublicFailure = T.make("PublicFailure", success=S.String, failure=S.ErrorInstance)
StructuredFailure = T.make("StructuredFailure", success=S.String, failure=S.Struct(Busy))
Defect = T.make("Defect", success=S.String)
_toolkit = K.make(Structured, Untyped, PublicFailure, StructuredFailure, Defect)
_handlers = _toolkit.to_layer(
    Structured.handler(lambda _, __: fx.succeed(Answer(answer="result"))),
    Untyped.handler(lambda _, __: fx.void),
    PublicFailure.handler(lambda _, __: fx.fail(Exception("Public failure"))),
    StructuredFailure.handler(lambda _, __: fx.fail(Busy(reason="busy", retryAfter="5"))),
    Defect.handler(lambda _, __: fx.die(RuntimeError("private defect"))),
)


def _registered() -> fx.Effect[M.McpServerService, Never, Scope]:
    @fx.gen
    def run():
        server = yield from M.make()
        yield from (
            M.register_toolkit(_toolkit)
            .pipe(fx.provide_service(M.McpServer, server))
            .pipe(fx.provide(_handlers))
        )
        return server

    return run


def _text(result: MS.CallToolResult) -> str:
    [block] = result["content"]
    return cast("Any", block)["text"]


@testing.effect
def test_lists_read_only_tools_as_non_destructive_unless_explicitly_marked():
    """McpServer / registerToolkit / lists read-only tools as non-destructive unless explicitly
    marked destructive"""
    harness = yield from stdio_harness(
        P.v2025_11_25, None, M.register_toolkit(_toolkit).pipe(fx.provide(_handlers))
    )
    yield from harness.initialize()
    listed = (yield from harness.send_request("tools/list", {}))["result"]["tools"]
    tools = {tool["name"]: tool for tool in listed}

    def hints(name: str) -> tuple[bool, bool]:
        annotations = tools[name]["annotations"]
        return annotations["readOnlyHint"], annotations["destructiveHint"]

    assert hints("Untyped") == (True, False)
    assert hints("Structured") == (True, True)
    assert hints("PublicFailure") == (False, True)


@testing.effect
def test_lists_output_schemas_only_for_structured_results():
    """McpServer / registerToolkit / lists output schemas only for structured tool results"""
    harness = yield from stdio_harness(
        P.v2025_11_25, None, M.register_toolkit(_toolkit).pipe(fx.provide(_handlers))
    )
    yield from harness.initialize()
    listed = (yield from harness.send_request("tools/list", {}))["result"]["tools"]
    tools = {tool["name"]: tool for tool in listed}
    assert tools["Structured"]["outputSchema"] == {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": True,
    }
    assert "outputSchema" not in tools["Untyped"]
    assert "outputSchema" not in tools["PublicFailure"]


class _Approved(TypedDict):
    approved: bool


def _approve(_: object, __: object) -> fx.Effect[bool, Never, MS.McpServerClient]:
    return (
        M.elicit(message="Approve", schema=S.Struct(_Approved))
        .map(lambda a: a["approved"])
        .or_die()
    )


@testing.effect
def test_should_route_a_clients_elicitation_result_to_the_pending_tool_call():
    """McpServer / stdio / should route a client's elicitation result to the pending tool call"""
    approve = T.make("approve", success=S.Boolean, dependencies=[MS.McpServerClient])
    tools = K.make(approve)
    registration = M.register_toolkit(tools).pipe(
        fx.provide(tools.to_layer(approve.handler(_approve)))
    )
    harness = yield from stdio_harness(P.v2025_06_18, None, registration)
    yield from harness.initialize({"elicitation": {}})
    call = yield from harness.start_request("tools/call", {"name": "approve", "arguments": {}})
    elicitation = yield from harness.await_outbound_method("elicitation/create")
    yield from harness.send(
        {
            "jsonrpc": "2.0",
            "id": elicitation["id"],
            "result": {"action": "accept", "content": {"approved": True}},
        }
    )
    assert (yield from call.response)["result"] == {
        "content": [{"type": "text", "text": "true"}],
        "isError": False,
    }


def _launched_stdio(
    tools: K.Toolkit[Any, Any, Any, Any],
    handlers: fx.layer.Layer[Any, Any, Any],
    stdin: Queue[bytes, Done],
    write: Callable[[str], fx.Effect[None]],
    on_stdin_end: M.OnStdinEnd = "drain",
) -> fx.Effect[fx.Fiber[Any, Any], Never, Any]:
    """Effect's ``Layer.launch(layerStdio(...))`` on its own fiber, ``write`` given each
    chunk written to standard output."""

    def output(*, end_on_done: bool = False) -> stdio.Output:
        def written(chunk: str | bytes) -> fx.Effect[None]:
            return write(chunk.decode() if isinstance(chunk, bytes) else chunk)

        return cast("stdio.Output", sink.for_each(written))

    registrations = fx.layer.effect_discard(M.register_toolkit(tools)).pipe(
        fx.layer.provide(handlers)
    )
    server = M.layer_stdio(
        name="TestServer",
        version="1.0.0",
        protocols=[P.v2025_06_18],
        registrations=registrations,
        on_stdin_end=on_stdin_end,
    ).pipe(fx.layer.provide(stdio.layer_test(stdin=stream.from_queue(stdin), stdout=output)))
    return server.launch().fork_scoped()


def _line(message: object) -> bytes:
    return (json.dumps(message) + "\n").encode()


_INITIALIZE_2025_06_18: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {"elicitation": {}},
        "clientInfo": {"name": "TestClient", "version": "1.0.0"},
    },
}
_INITIALIZED: dict[str, Any] = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_CALL_HOLD: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {"name": "hold"},
}


def _written(output: list[str]) -> list[Any]:
    return [json.loads(line) for line in "".join(output).strip().split("\n")]


@testing.effect
def test_should_interrupt_active_tool_handlers_when_stdin_ends_with_on_stdin_end_interrupt():
    """McpServer / stdio / should interrupt active tool handlers and exit without remote cancellation when stdin ends with onStdinEnd interrupt"""  # noqa: E501
    stdin = Queue[bytes, Done]()
    output: list[str] = []
    started = Deferred[None]()
    interrupted: list[bool] = []
    hold = T.make("hold", success=S.String, dependencies=[MS.McpServerClient])
    tools = K.make(hold)

    def handle(_: object, __: object) -> fx.Effect[str, Never, MS.McpServerClient]:
        return (
            M.elicit(message="Approve", schema=S.Struct(_Approved))
            .as_("done")
            .or_die()
            .on_interrupt(fx.sync(lambda: interrupted.append(True)))
        )

    def write(line: str) -> fx.Effect[None]:
        output.append(line)
        return started.succeed(None).as_void() if "elicitation/create" in line else fx.void

    server = yield from _launched_stdio(
        tools, tools.to_layer(hold.handler(handle)), stdin, write, on_stdin_end="interrupt"
    )
    for message in (_INITIALIZE_2025_06_18, _INITIALIZED, _CALL_HOLD):
        yield from stdin.offer(_line(message))
    yield from started.wait()
    yield from stdin.end()

    yield from server.await_exit()
    assert interrupted == [True]
    # The initialize reply and the pending elicitation, with no notifications/cancelled.
    assert [m.get("method", m.get("id")) for m in _written(output)] == [1, "elicitation/create"]


@testing.effect
def test_run_stdio_returns_when_stdin_ends_with_on_stdin_end_interrupt():
    """Not an Effect title: the session ends by itself once its output has gone out. It ended
    as interrupted, so ``run_main`` exited 130."""
    output: list[str] = []
    session = M.run_stdio(
        name="s", version="1", protocols=[P.v2025_06_18], on_stdin_end="interrupt"
    ).pipe(fx.provide(M.layer))
    stdin = stream.make(_line(_INITIALIZE_2025_06_18))
    write = _output_to(lambda chunk: fx.sync(lambda: output.append(chunk)))
    exit = yield from session.pipe(fx.provide(stdio.layer_test(stdin=stdin, stdout=write))).exit()
    assert exit == fx.Success(None)
    assert [m["id"] for m in _written(output)] == [1]


@testing.effect
def test_should_finalize_interrupted_tool_handlers_without_replying_when_interrupted():
    """McpServer / stdio / should finalize interrupted tool handlers without replying when the server is interrupted"""  # noqa: E501
    stdin = Queue[bytes, Done]()
    output: list[str] = []
    started = Deferred[None]()
    finalized: list[bool] = []
    hold = T.make("hold", success=S.String)
    tools = K.make(hold)

    def handle(_: object, __: object) -> fx.Effect[str]:
        return (
            started.succeed(None)
            .and_then(fx.never)
            .ensuring(fx.yield_now().and_then(fx.sync(lambda: finalized.append(True))))
        )

    replied = Deferred[None]()

    def write(line: str) -> fx.Effect[None]:
        return fx.sync(lambda: output.append(line)).and_then(replied.succeed(None)).as_void()

    server = yield from _launched_stdio(tools, tools.to_layer(hold.handler(handle)), stdin, write)
    for message in (_INITIALIZE_2025_06_18, _INITIALIZED, _CALL_HOLD):
        yield from stdin.offer(_line(message))
    # The reply is written on the writer's own fiber, which may not have run yet.
    yield from replied.wait()
    yield from started.wait()

    yield from server.interrupt()
    assert finalized == [True]
    # Only the initialize reply: the interrupted call is abandoned.
    assert [m["id"] for m in _written(output)] == [1]


class _OkResult(TypedDict):
    ok: bool


@testing.effect
def test_omits_output_schema_for_absent_results():
    """McpServer / registerToolkit / omits outputSchema on 2026-07-28 for absent results while preserving null and structured schemas"""  # noqa: E501
    tools = K.make(
        T.make("VoidTool"),
        T.make("UndefinedTool", success=S.Undefined),
        T.make("SuspendedVoidTool", success=S.suspend(lambda: S.Void)),
        T.make("AbsentUnionTool", success=S.Union(S.Void, S.Undefined)),
        T.make("NullTool", success=S.Null),
        T.make("UndefinedOrTool", success=S.Union(S.String, S.Undefined)),
        T.make("ObjectTool", success=S.Struct(_OkResult)),
    )
    handlers = tools.to_layer(
        *(
            tool.handler(lambda _p, _c: fx.succeed(None))
            for name, tool in tools.tools.items()
            if name != "ObjectTool"
        ),
        tools.tools["ObjectTool"].handler(lambda _p, _c: fx.succeed({"ok": True})),
    )
    client = yield from mcp_test.make_client(
        M.toolkit(tools).pipe(fx.provide(handlers)), protocols=[P.v2026_07_28]
    )
    listed = {tool["name"]: tool for tool in (yield from client.list_tools({}))["tools"]}

    def call(name: str) -> fx.Effect[MS.CallToolResult, MS.McpError | MS.InputRequired]:
        return client.call_tool({"name": name, "arguments": {}})

    for name in ("VoidTool", "UndefinedTool", "SuspendedVoidTool", "AbsentUnionTool"):
        assert "outputSchema" not in listed[name], name
        result = yield from call(name)
        assert result.get("isError") is not True
        assert result["content"] == []
        assert "structuredContent" not in result
    assert listed["NullTool"].get("outputSchema") == {"type": "null"}
    null_result = yield from call("NullTool")
    assert "structuredContent" in null_result
    assert null_result.get("structuredContent") is None
    assert listed["UndefinedOrTool"].get("outputSchema") == {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    undefined_or = yield from call("UndefinedOrTool")
    assert "structuredContent" in undefined_or
    assert undefined_or.get("structuredContent") is None
    assert listed["ObjectTool"].get("outputSchema", {}).get("type") == "object"
    assert (yield from call("ObjectTool")).get("structuredContent") == {"ok": True}


@testing.effect
def test_keeps_void_tool_results_successful():
    """McpServer / registerToolkit / keeps void tool results successful"""
    server = yield from _registered()
    result = yield from _direct(server.call_tool({"name": "Untyped", "arguments": {}}))
    assert result == {"isError": False, "content": []}


@testing.effect
def test_carries_object_tool_results_as_structured_content():
    """McpServer / registerToolkit / carries object tool results as structured content"""
    server = yield from _registered()
    result = yield from _direct(server.call_tool({"name": "Structured", "arguments": {}}))
    assert result.get("structuredContent") == {"answer": "result"}
    assert result["content"] == [
        {"type": "text", "text": json.dumps({"answer": "result"}, separators=(",", ":"))}
    ]


@testing.effect
def test_returns_messages_for_declared_handler_failures():
    """McpServer / registerToolkit / returns schema-validated messages for declared handler failures"""  # noqa: E501
    server = yield from _registered()
    result = yield from _direct(server.call_tool({"name": "PublicFailure", "arguments": {}}))
    assert result.get("isError") is True
    assert _text(result) == "Public failure"
    assert "structuredContent" not in result


@testing.effect
def test_encodes_declared_non_error_failures():
    """McpServer / registerToolkit / encodes declared non-Error failures without structured content or internal diagnostics"""  # noqa: E501
    server = yield from _registered()
    result = yield from _direct(server.call_tool({"name": "StructuredFailure"}))
    assert result.get("isError") is True
    assert "structuredContent" not in result
    assert json.loads(_text(result)) == {"reason": "busy", "retryAfter": "5"}


@testing.effect
def test_scrubs_handler_defects():
    """McpServer / registerToolkit / logs handler defects with reportErrors=true and scrubs the client message"""  # noqa: E501
    server = yield from _registered()
    result = yield from _direct(server.call_tool({"name": "Defect", "arguments": {}}))
    assert result.get("isError") is True
    assert _text(result) == M.INTERNAL_TOOL_ERROR_MESSAGE
    assert "structuredContent" not in result


@testing.effect
def test_keeps_unknown_tools_as_protocol_errors():
    """McpServer / registerToolkit / keeps unknown tools as protocol errors"""
    server = yield from _registered()
    error = yield from _direct(server.call_tool({"name": "UnknownTool", "arguments": {}})).flip()
    assert error.code == MS.InvalidParams.CODE
    assert str(error) == "Tool 'UnknownTool' not found"


class Params(TypedDict):
    first: str
    second: float


@testing.effect
def test_reports_parameter_errors_without_invoking_the_handler():
    """McpServer / registerToolkit / reports all non-strict parameter errors while ignoring unknown keys"""  # noqa: E501
    invoked: list[bool] = []
    tool = T.make("NonStrictTool", parameters=S.Struct(Params), success=S.String)
    kit = K.make(tool)
    server = yield from M.make()
    yield from (
        M.register_toolkit(kit)
        .pipe(fx.provide_service(M.McpServer, server))
        .pipe(
            fx.provide(
                kit.to_layer(
                    tool.handler(lambda _, __: fx.sync(lambda: invoked.append(True)).as_("ok"))
                )
            )
        )
    )
    cases: list[MS.JsonObject] = [{"first": 1, "second": "invalid", "extra": True}, {"extra": True}]
    for arguments in cases:
        error = yield from _direct(
            server.call_tool({"name": "NonStrictTool", "arguments": arguments})
        ).flip()
        assert error.code == MS.InvalidParams.CODE
        assert '["first"]' in str(error)
        assert '["second"]' in str(error)
        assert '["extra"]' not in str(error)
        assert invoked == []


@testing.effect
def test_dies_when_parameters_are_not_object_rooted():
    """McpServer / registerToolkit / dies with a message naming the tool when parameters are not object-rooted / union of structs"""  # noqa: E501

    class Start(TypedDict):
        id: str

    class Stop(TypedDict):
        reason: str

    class EchoParams(TypedDict):
        text: str

    echo = T.make("echo", parameters=S.Struct(EchoParams), success=S.String)
    act = T.make("act", parameters=S.Union(S.Struct(Start), S.Struct(Stop)), success=S.String)
    kit = K.make(echo, act)
    handlers = kit.to_layer(
        echo.handler(lambda p, _: fx.succeed(p["text"])),
        act.handler(lambda _, __: fx.succeed("ok")),
    )
    server = yield from M.make()
    exit = yield from (
        M.register_toolkit(kit)
        .pipe(fx.provide_service(M.McpServer, server))
        .pipe(fx.provide(handlers))
        .exit()
    )
    assert isinstance(exit, fx.Failure)
    assert "cannot register tool 'act'" in str(exit.cause.squash())
    assert server.tools == ()


# --- direct service ------------------------------------------------------------------------


@testing.effect
def test_returns_from_completion_notification_without_a_transport():
    """McpServer / direct service / should return from completion notification when no transport is running"""  # noqa: E501
    server = yield from M.make()
    yield from server.notify_elicitation_complete(1, "elicitation-1")


@testing.effect
def test_completes_notification_emitting_tools_without_a_transport():
    """McpServer / direct service / should complete notification-emitting tools without a running transport"""  # noqa: E501
    server = yield from M.make()
    yield from server.add_tool(
        ToolEntry(
            {"name": "Emit", "inputSchema": {"type": "object"}},
            Context.empty(),
            lambda _: server.notify("notifications/message", {"level": "error", "data": "x"}).as_(
                cast("MS.CallToolResult", {"content": []})
            ),
        )
    )
    result = yield from _direct(server.call_tool({"name": "Emit"}))
    assert result["content"] == []


@testing.effect
def test_fails_when_a_resource_uri_is_unknown():
    """McpServer / direct service / should fail when a resource URI is unknown"""
    server = yield from M.make()
    error = yield from _direct(server.find_resource("file:///unknown")).flip()
    assert isinstance(error, MS.InvalidParams)
    assert str(error) == "Resource 'file:///unknown' not found"


@testing.effect
def test_resolves_an_http_resource_template():
    """McpServer / direct service / should resolve an HTTP resource template"""
    server = yield from M.make()
    yield from M.register_resource_template(
        M.uri_template("https://example.test/docs/", S.String),
        name="document",
        content=lambda _uri, name: fx.succeed(name),
    ).pipe(fx.provide_service(M.McpServer, server))
    uri = "https://example.test/docs/alice"
    result = yield from _direct(server.find_resource(uri))
    assert result["contents"] == [{"uri": uri, "text": "alice"}]


class CountParams(TypedDict):
    count: float


@testing.effect
def test_passes_decoded_values_to_prompt_handlers():
    """McpServer / direct service / should pass decoded values to prompt handlers"""
    server = yield from M.make()
    yield from M.register_prompt(
        name="count",
        parameters=S.Struct(CountParams, count=S.FiniteFromString),
        completion={"count": lambda _value, _context: fx.succeed([13])},
        content=lambda p: fx.succeed(f"{p['count']:.0f}"),
    ).pipe(fx.provide_service(M.McpServer, server))
    result = yield from _direct(server.get_prompt_result("count", {"count": "12"}))
    completion = yield from _direct(
        server.completion(
            {
                "ref": {"type": "ref/prompt", "name": "count"},
                "argument": {"name": "count", "value": "1"},
            }
        )
    )
    assert result["messages"] == [{"role": "user", "content": {"type": "text", "text": "12"}}]
    assert completion["completion"]["values"] == ["13"]


@testing.effect
def test_passes_none_to_a_low_level_tool_handler_without_arguments():
    """McpServer / direct service / should pass undefined to a low-level tool handler when arguments are omitted"""  # noqa: E501
    received: list[object] = []
    server = yield from M.make()

    def handle(payload: object) -> fx.Effect[MS.CallToolResult]:
        received.append(payload)
        return fx.succeed(cast("MS.CallToolResult", {"content": []}))

    yield from server.add_tool(
        ToolEntry(
            {"name": "omitted", "inputSchema": {"type": "object", "properties": {}}},
            Context.empty(),
            handle,
        )
    )
    yield from _direct(server.call_tool({"name": "omitted"}))
    assert received == [None]


@testing.effect
def test_provides_the_request_context_to_handlers():
    """McpServer / direct service / should provide the neutral request service to handlers"""
    received: list[str] = []
    server = yield from M.make()

    def handle(_: object) -> fx.Effect[MS.CallToolResult, Any, Any]:
        return MS.McpRequestContext().map(
            lambda request: (
                received.append(request.protocol_version),
                cast("MS.CallToolResult", {"content": []}),
            )[1]
        )

    yield from server.add_tool(
        ToolEntry(
            {"name": "request-services", "inputSchema": {"type": "object"}}, Context.empty(), handle
        )
    )
    yield from _direct(server.call_tool({"name": "request-services"}))
    assert received == ["2025-06-18"]


# --- HTTP ----------------------------------------------------------------------------------

URL = "http://localhost/mcp"
ACCEPT = "application/json, text/event-stream"


def _initialize(protocol_version: str = "2025-11-25") -> dict[str, Any]:
    params = {"protocolVersion": protocol_version, "capabilities": {}, "clientInfo": CLIENT_INFO}
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}


INITIALIZE = _initialize()


def _http(
    protocols: tuple[P.AnyProtocolAdapter, ...] = (P.v2025_11_25,),
    *,
    allow_session_termination: bool = False,
) -> fx.Effect[HttpClientService[Any, Any], Any, Any]:
    app = M.layer_http(
        name="test-server",
        version="1.0.0",
        path="/mcp",
        protocols=protocols,
        allow_session_termination=allow_session_termination,
    )
    return in_memory_http(app)


def _post(
    http: HttpClientService[Any, Any], body: object, headers: dict[str, str] | None = None
) -> fx.Effect[HttpClientResponse, Any]:
    request = (
        R.post(URL)
        .set_headers({"accept": ACCEPT, **(headers or {})})
        .body_text(json.dumps(body), "application/json")
    )
    return http.execute(request)


@testing.effect
def test_rejects_browser_origins_by_default():
    """McpServer / should reject browser Origins by default while accepting Origin-less clients"""
    http = yield from _http()
    assert (yield from _post(http, INITIALIZE)).status == 200
    rejected = yield from _post(
        http, {**INITIALIZE, "id": 2}, {"origin": "https://browser.example"}
    )
    assert rejected.status == 403


@testing.effect
def test_replays_the_selected_protocol_header():
    """McpServer / should replay the selected protocol header when a session is initialized"""
    http = yield from _http((P.v2025_06_18,))
    response = yield from _post(http, _initialize("2025-03-26"))
    assert response.headers.get("mcp-protocol-version") == "2025-06-18"
    session = response.headers.get("mcp-session-id")
    assert session is not None
    ping = yield from _post(
        http,
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"mcp-session-id": session, "mcp-protocol-version": "2025-06-18"},
    )
    assert ping.headers.get("mcp-protocol-version") == "2025-06-18"


@testing.effect
def test_returns_400_when_a_request_omits_the_session_id():
    """McpServer / should return 400 when a non-initialize request omits the MCP session id"""
    http = yield from _http()
    response = yield from _post(
        http, {"jsonrpc": "2.0", "id": 0, "method": "tools/list", "params": {}}
    )
    assert response.status == 400


@testing.effect
def test_negotiates_initialize_on_an_unsupported_protocol_version():
    """McpServer / negotiates an initialize request from a client on an unsupported protocol version"""  # noqa: E501
    http = yield from _http((P.v2025_11_25,))
    response = yield from _post(
        http, _initialize("2025-06-18"), {"mcp-protocol-version": "2025-06-18"}
    )
    assert response.status == 200
    assert response.headers.get("mcp-protocol-version") == "2025-11-25"
    assert response.headers.get("mcp-session-id") is not None


@testing.effect
def test_rejects_unsupported_http_methods():
    """McpServer / rejects unsupported HTTP methods without disturbing an initialized session"""
    http = yield from _http()
    initialized = yield from _post(http, INITIALIZE)
    session = initialized.headers.get("mcp-session-id")
    assert session is not None
    rejected = yield from http.execute(R.put(URL).set_headers({"mcp-session-id": session}))
    assert rejected.status == 405
    assert rejected.headers.get("allow") == "POST"
    ping = yield from _post(
        http,
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"mcp-session-id": session, "mcp-protocol-version": "2025-11-25"},
    )
    assert ping.status == 200


@testing.effect
def test_advertises_delete_when_termination_is_enabled():
    """McpServer / advertises DELETE on unsupported methods when stateful termination is enabled"""
    http = yield from _http(allow_session_termination=True)
    rejected = yield from http.execute(R.put(URL))
    assert rejected.status == 405
    assert rejected.headers.get("allow") == "POST, DELETE"


@testing.effect
def test_terminates_a_session_on_delete():
    """McpServer / terminates an HTTP session on DELETE without a protocol header when allowSessionTermination is set"""  # noqa: E501
    http = yield from _http(allow_session_termination=True)
    session = (yield from _post(http, INITIALIZE)).headers.get("mcp-session-id")
    assert session is not None
    deleted = yield from http.execute(R.delete(URL).set_headers({"mcp-session-id": session}))
    assert deleted.status == 204
    after = yield from _post(
        http,
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"mcp-session-id": session, "mcp-protocol-version": "2025-11-25"},
    )
    assert after.status == 404


@testing.effect
def test_rejects_delete_with_a_missing_or_unknown_session():
    """McpServer / rejects DELETE with a missing or unknown session id when termination is enabled"""  # noqa: E501
    http = yield from _http(allow_session_termination=True)
    missing = yield from http.execute(R.delete(URL))
    unknown = yield from http.execute(R.delete(URL).set_headers({"mcp-session-id": "unknown"}))
    assert missing.status == 400
    yield from assert_rejection(unknown, 404, "initialize", "MCP-Session-Id")


@testing.effect
def test_returns_an_empty_202_for_notifications():
    """McpServer / returns an empty 202 for notifications and responses and remains successful for request POSTs"""  # noqa: E501
    http = yield from _http()
    session = (yield from _post(http, INITIALIZE)).headers.get("mcp-session-id")
    assert session is not None
    headers = {"mcp-session-id": session, "mcp-protocol-version": "2025-11-25"}
    notified = yield from _post(
        http, {"jsonrpc": "2.0", "method": "notifications/initialized"}, headers
    )
    assert notified.status == 202
    assert (yield from notified.text) == ""
    listed = yield from _post(http, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers)
    assert listed.status == 200
    assert json.loads((yield from listed.text))["result"]["tools"] == []


# --- HTTP streams read as they arrive -------------------------------------------------------


def _blocking_tool(name: str, handle: Any) -> fx.Effect[None, Any, M.McpServer]:
    entry = ToolEntry({"name": name, "inputSchema": {"type": "object"}}, Context.empty(), handle)
    return M.McpServer().flat_map(lambda server: server.add_tool(entry))


def _blocking_tool_entry(tool: Any) -> fx.Effect[None, Any, M.McpServer]:
    entry = ToolEntry(tool, Context.empty(), lambda _: fx.succeed({"content": []}))
    return M.McpServer().flat_map(lambda server: server.add_tool(entry))


@testing.effect
def test_should_interrupt_tool_work_when_its_non_resumable_http_response_is_disconnected():
    """McpServer / should interrupt tool work when its non-resumable HTTP response is disconnected"""  # noqa: E501
    interrupted = Deferred[None]()
    protocol = P.v2025_03_26

    @fx.gen
    def registration():
        server = yield from M.McpServer()

        def wait(_: object) -> fx.Effect[Any]:
            return (
                server.notify("notifications/message", {"level": "error", "data": "running"})
                .and_then(fx.never)
                .on_interrupt(interrupted.succeed(None))
            )

        yield from _blocking_tool("Wait", wait)

    harness = yield from http_harness(server_layer("HttpDisconnect", (protocol,), registration))
    headers = yield from initialize_session(harness, protocol)
    response = yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": "wait",
            "method": "tools/call",
            "params": {"name": "Wait", "arguments": {}},
        },
        headers,
    )
    stream = yield from sse_reader(response)
    assert (yield from stream.take())["method"] == "notifications/message"
    yield from stream.cancel
    yield from interrupted.wait()


@testing.effect
def test_interrupts_an_in_flight_tool_on_delete_and_returns_404_for_its_pending_post():
    """McpServer / interrupts an in-flight tool on DELETE and returns 404 for its pending POST"""
    started, interrupted = Deferred[None](), Deferred[None]()
    protocol = P.v2025_11_25

    def blocked(_: object) -> fx.Effect[Any]:
        return started.succeed(None).and_then(fx.never).on_interrupt(interrupted.succeed(None))

    harness = yield from http_harness(
        server_layer(
            "SessionDelete",
            (protocol,),
            _blocking_tool("Blocked", blocked),
            allow_session_termination=True,
        )
    )
    headers = yield from initialize_session(harness, protocol)
    pending = yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": "blocked-tool",
            "method": "tools/call",
            "params": {"name": "Blocked", "arguments": {}},
        },
        headers,
    ).fork_scoped()
    yield from started.wait()
    assert (yield from harness.request("DELETE", None, headers)).status == 204
    yield from interrupted.wait()
    assert (yield from pending.join()).status == 404


@testing.effect
def test_closes_an_already_started_elicitation_stream_on_delete():
    """McpServer / closes an already-started elicitation stream on DELETE"""
    interrupted = Deferred[None]()
    protocol = P.v2025_11_25
    request: Any = {
        "mode": "url",
        "message": "Authorize access",
        "url": "https://example.com/authorize",
        "elicitationId": "authorization-1",
    }

    def authorize(_: object) -> fx.Effect[Any, Any, Any]:
        return (
            MS.McpServerClient()
            .flat_map(lambda client: client.get_client)
            .flat_map(lambda reverse: reverse.elicit(request))
            .as_(cast("MS.CallToolResult", {"content": []}))
            .or_die()
            .on_interrupt(interrupted.succeed(None))
        )

    harness = yield from http_harness(
        server_layer(
            "SessionDelete",
            (protocol,),
            _blocking_tool("Authorize", authorize),
            allow_session_termination=True,
        )
    )
    headers = yield from initialize_session(harness, protocol, {"elicitation": {"url": {}}})
    response = yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": "authorize-tool",
            "method": "tools/call",
            "params": {"name": "Authorize", "arguments": {}},
        },
        headers,
    )
    stream = yield from sse_reader(response)
    elicitation = yield from stream.take()
    assert elicitation["method"] == "elicitation/create"
    assert "id" in elicitation
    assert (yield from harness.request("DELETE", None, headers)).status == 204
    yield from interrupted.wait()
    remaining = yield from stream.drain()
    assert not any(message.get("id") == "authorize-tool" for message in remaining)


def _session_ping(id: int) -> Json:
    return {"jsonrpc": "2.0", "id": id, "method": "ping"}


@testing.effect
def test_evicts_the_least_recently_used_idle_http_session_at_max_sessions():
    """McpServer / evicts the least recently used idle HTTP session when maxSessions is reached"""
    protocol = P.v2025_11_25
    harness = yield from http_harness(server_layer("SessionLimit", (protocol,), max_sessions=2))
    first = yield from initialize_session(harness, protocol)
    second = yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(1), first)).status == 200
    third = yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(2), second)).status == 404
    assert (yield from harness.post(_session_ping(3), first)).status == 200
    assert (yield from harness.post(_session_ping(4), third)).status == 200


@testing.effect
def test_keeps_an_http_session_with_an_in_flight_stream_alive_past_max_sessions():
    """McpServer / keeps an HTTP session with an in-flight stream alive past maxSessions until the stream completes"""  # noqa: E501
    protocol = P.v2025_11_25
    elicit: Any = {
        "mode": "url",
        "message": "Authorize access",
        "url": "https://example.com/authorize",
        "elicitationId": "authorization-1",
    }
    authorized: Any = {"content": [{"type": "text", "text": "authorized"}]}

    def authorize(_: object) -> fx.Effect[Any, Any, Any]:
        return (
            MS.McpServerClient()
            .flat_map(lambda client: client.get_client)
            .flat_map(lambda reverse: reverse.elicit(elicit))
            .as_(authorized)
            .or_die()
        )

    registration = _blocking_tool("Authorize", authorize)
    harness = yield from http_harness(
        server_layer("SessionLimit", (protocol,), registration, max_sessions=1)
    )
    active = yield from initialize_session(harness, protocol, {"elicitation": {"url": {}}})
    call: dict[str, Any] = {"name": "Authorize", "arguments": {}}
    response = yield from harness.post(
        {"jsonrpc": "2.0", "id": "authorize-tool", "method": "tools/call", "params": call}, active
    )
    stream = yield from sse_reader(response)
    elicitation = yield from stream.take()
    assert elicitation["method"] == "elicitation/create"

    other = yield from initialize_session(harness, protocol)
    accepted = {"jsonrpc": "2.0", "id": elicitation["id"], "result": {"action": "accept"}}
    assert (yield from harness.post(accepted, active)).status == 202
    remaining = yield from stream.drain()
    [completion] = [message for message in remaining if message.get("id") == "authorize-tool"]
    assert completion["result"]["content"] == authorized["content"]

    yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(2), active)).status == 404
    assert (yield from harness.post(_session_ping(3), other)).status == 404


@testing.effect
def test_validates_max_sessions_and_accepts_unbounded():
    """McpServer / validates maxSessions and accepts unbounded"""
    protocol = P.v2025_11_25
    for limit in (0, -1, 1.5, math.nan, math.inf):
        served = server_layer("SessionLimit", (protocol,), max_sessions=cast("Any", limit))
        error = yield from http_harness(served).flip()
        assert isinstance(error, IllegalArgumentError), limit
    harness = yield from http_harness(
        server_layer("SessionLimit", (protocol,), max_sessions="unbounded")
    )
    first = yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(1), first)).status == 200


@testing.effect
def test_protects_a_new_http_session_until_its_initialize_response_completes():
    """McpServer / protects a newly initialized HTTP session until its initialize response completes"""  # noqa: E501
    protocol = P.v2025_11_25
    paused, release = Deferred[None](), Deferred[None]()

    def pause(
        request: ServerRequest, response: HttpServerResponse
    ) -> fx.Effect[HttpServerResponse]:
        if request.headers.get("x-pause") != "1":
            return fx.succeed(response)
        return paused.succeed(None).and_then(release.wait()).as_(response)

    def pausing(app: http_effect.HttpApp[Any, Any]) -> http_effect.HttpApp[Any, Any]:
        return http_effect.append_pre_response_handler(pause).and_then(app)

    served = server_layer("SessionLimit", (protocol,), max_sessions=1)
    harness = yield from http_harness(layer.merge(served, router.middleware(pausing, global_=True)))
    info = {"name": "test", "version": "1.0.0"}
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": info}
    initialize = {"jsonrpc": "2.0", "id": "init-1", "method": "initialize", "params": params}
    pending = yield from harness.post(initialize, {"x-pause": "1"}).fork_scoped()
    yield from paused.wait()

    yield from initialize_session(harness, protocol)
    yield from release.succeed(None)

    first = {"Mcp-Session-Id": (yield from pending.join()).headers["mcp-session-id"]}
    assert (yield from harness.post(_session_ping(1), first)).status == 200

    yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(2), first)).status == 404


@testing.effect
def test_does_not_pin_a_legacy_http_session_from_a_stateless_subscription():
    """McpServer / does not pin a legacy HTTP session from a stateless subscription carrying its session header"""  # noqa: E501
    protocol = P.v2025_11_25
    harness = yield from http_harness(
        server_layer("MixedSessionLimit", (P.v2026_07_28, protocol), max_sessions=1)
    )
    legacy = yield from initialize_session(harness, protocol)
    metadata: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    response = yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": "sub-1",
            "method": "subscriptions/listen",
            "params": {"notifications": {"toolsListChanged": True}, "_meta": metadata},
        },
        {
            "Mcp-Session-Id": legacy["Mcp-Session-Id"],
            "Mcp-Protocol-Version": "2026-07-28",
            "Mcp-Method": "subscriptions/listen",
        },
    )
    subscription = yield from sse_reader(response)
    acknowledged = yield from subscription.take()
    assert acknowledged["method"] == "notifications/subscriptions/acknowledged"

    yield from initialize_session(harness, protocol)
    assert (yield from harness.post(_session_ping(1), legacy)).status == 404


@testing.effect
def test_should_deliver_url_elicitation_completion_before_the_tool_result():
    """McpServer / should deliver URL elicitation completion before the tool result when the tool awaits notification delivery"""  # noqa: E501
    completed = Deferred[None]()
    protocol = P.v2025_11_25
    request: Any = {
        "mode": "url",
        "message": "Authorize access",
        "url": "https://example.com/authorize",
        "elicitationId": "authorization-1",
    }

    @fx.gen
    def registration():
        server = yield from M.McpServer()

        def authorize(_: object) -> fx.Effect[Any, Any, Any]:
            @fx.gen
            def run():
                client = yield from MS.McpServerClient()
                reverse = yield from client.get_client
                yield from reverse.elicit(request)
                yield from completed.wait()
                yield from server.notify_elicitation_complete(client.client_id, "authorization-1")
                return {"content": [{"type": "text", "text": "Authorized"}]}

            return run.or_die()

        yield from server.add_tool(
            ToolEntry(
                {"name": "Authorize", "inputSchema": {"type": "object"}}, Context.empty(), authorize
            )
        )

    harness = yield from http_harness(
        server_layer("UrlElicitationCompletion", (protocol,), registration)
    )
    headers = yield from initialize_session(harness, protocol, {"elicitation": {"url": {}}})
    response = yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": "authorize-tool",
            "method": "tools/call",
            "params": {"name": "Authorize", "arguments": {}},
        },
        headers,
    )
    stream = yield from sse_reader(response)
    elicitation = yield from stream.take()
    assert elicitation["method"] == "elicitation/create"
    assert "id" in elicitation
    accepted = yield from harness.post(
        {"jsonrpc": "2.0", "id": elicitation["id"], "result": {"action": "accept"}}, headers
    )
    assert accepted.status == 202
    yield from completed.succeed(None)
    complete = yield from stream.take()
    assert complete["method"] == "notifications/elicitation/complete"
    assert complete["params"] == {"elicitationId": "authorization-1"}
    result = yield from stream.take()
    assert result["id"] == "authorize-tool"
    assert result["result"] == {"content": [{"type": "text", "text": "Authorized"}]}
    assert (yield from stream.drain()) == []


@testing.effect
def test_should_honor_the_legacy_http_session_log_level_when_delivering_notifications():
    """McpServer / should honor the legacy HTTP session log level when delivering notifications"""
    protocol = P.v2025_11_25

    @fx.gen
    def registration():
        server = yield from M.McpServer()

        @fx.gen
        def emit():
            for level, data in (("warning", "filtered"), ("error", "delivered")):
                yield from server.notify("notifications/message", {"level": level, "data": data})
            return cast("MS.CallToolResult", {"content": []})

        yield from server.add_tool(
            ToolEntry(
                {"name": "Emit", "inputSchema": {"type": "object"}}, Context.empty(), lambda _: emit
            )
        )

    harness = yield from http_harness(server_layer("SessionLogLevel", (protocol,), registration))
    headers = yield from initialize_session(harness, protocol)
    configured = yield from harness.post(
        {"jsonrpc": "2.0", "id": 2, "method": "logging/setLevel", "params": {"level": "error"}},
        headers,
    )
    assert configured.status == 200
    response = yield from harness.post(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "Emit"}}, headers
    )
    stream = yield from sse_reader(response)
    messages = yield from stream.drain()
    logs = [m["params"] for m in messages if m.get("method") == "notifications/message"]
    assert logs == [{"level": "error", "data": "delivered"}]
    assert messages[-1]["id"] == 3
    assert messages[-1]["result"] == {"content": []}


@testing.effect
def test_should_deliver_stateless_request_notifications_over_stdio():
    """McpServer / should deliver stateless request notifications over stdio"""

    @fx.gen
    def registration():
        server = yield from M.McpServer()

        @fx.gen
        def emit():
            for level, data in (("info", "filtered"), ("error", "delivered")):
                yield from server.notify("notifications/message", {"level": level, "data": data})
            yield from server.notify(
                "notifications/progress", {"progressToken": "token", "progress": 1}
            )
            return cast("MS.CallToolResult", {"content": []})

        yield from server.add_tool(
            ToolEntry(
                {"name": "Emit", "inputSchema": {"type": "object"}}, Context.empty(), lambda _: emit
            )
        )

    harness = yield from stdio_harness(P.v2026_07_28, None, registration)
    meta = {"io.modelcontextprotocol/logLevel": "warning", "progressToken": "token"}
    params = harness.with_metadata({"name": "Emit", "_meta": meta})
    yield from harness.send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params})
    logged = yield from harness.receive()
    assert logged["method"] == "notifications/message"
    assert logged["params"] == {"level": "error", "data": "delivered"}
    progress = yield from harness.receive()
    assert progress["method"] == "notifications/progress"
    assert progress["params"] == {"progressToken": "token", "progress": 1}
    assert (yield from harness.receive())["id"] == 2


@testing.effect
def test_should_accept_batches_after_falling_back_to_a_stateful_protocol():
    """McpServer / should accept batches after falling back to a stateful protocol"""
    harness = yield from stdio_harness(P.v2025_03_26, [P.v2026_07_28, P.v2025_03_26])
    initialized = yield from harness.send_request(
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "fallback-client", "version": "1.0.0"},
        },
        1,
    )
    assert initialized["result"]["protocolVersion"] == "2025-03-26"
    yield from harness.send_notification("notifications/initialized")
    yield from harness.send_raw(
        json.dumps(
            [
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            ]
        )
    )
    batch: Any = yield from harness.receive()
    assert sorted(batch, key=lambda reply: reply["id"]) == [
        {"jsonrpc": "2.0", "id": 2, "result": {}},
        {"jsonrpc": "2.0", "id": 3, "result": {}},
    ]


_WAIT_CALL: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": "wait",
    "method": "tools/call",
    "params": {"name": "Wait", "arguments": {}},
}


def _waiting_tool(
    interrupted: Deferred[None], started: Deferred[None] | None = None
) -> fx.Effect[None, Any, M.McpServer]:
    """``Wait``: logs (when no one waits on ``started``), then runs until interrupted."""

    @fx.gen
    def registration():
        server = yield from M.McpServer()

        def wait(_: object) -> fx.Effect[Any]:
            before = (
                server.notify("notifications/message", {"level": "error", "data": "running"})
                if started is None
                else started.succeed(None)
            )
            return before.and_then(fx.never).on_interrupt(interrupted.succeed(None))

        yield from _blocking_tool("Wait", wait)

    return registration


@testing.effect
def test_a_caller_leaving_before_any_message_interrupts_the_request():
    """Not an Effect title; aborting the POST under Effect's harness interrupts
    the handler, with no event written yet."""
    started, interrupted = Deferred[None](), Deferred[None]()
    protocol = P.v2025_03_26
    harness = yield from http_harness(
        server_layer("Abort", (protocol,), _waiting_tool(interrupted, started))
    )
    headers = yield from initialize_session(harness, protocol)
    pending = yield from harness.post(_WAIT_CALL, headers).fork()
    yield from started.wait()
    yield from pending.interrupt()
    yield from interrupted.wait()


@testing.effect
def test_a_reader_leaving_a_batch_stream_interrupts_its_requests():
    """Not an Effect title; cancelling a batch's event stream under Effect's
    harness interrupts its requests, as for one request."""
    interrupted = Deferred[None]()
    protocol = P.v2025_03_26
    harness = yield from http_harness(
        server_layer("BatchDisconnect", (protocol,), _waiting_tool(interrupted))
    )
    headers = yield from initialize_session(harness, protocol)
    reader = yield from sse_reader((yield from harness.post([_WAIT_CALL], headers)))
    assert (yield from reader.take())["method"] == "notifications/message"
    yield from reader.cancel
    yield from interrupted.wait()


@testing.effect
def test_a_batch_pending_when_its_session_is_deleted_gets_404():
    """Not an Effect title; under Effect's harness a pending batch POST gets
    404 when DELETE ends its session, as one request does."""
    started, interrupted = Deferred[None](), Deferred[None]()
    protocol = P.v2025_03_26
    harness = yield from http_harness(
        server_layer(
            "BatchDelete",
            (protocol,),
            _waiting_tool(interrupted, started),
            allow_session_termination=True,
        )
    )
    headers = yield from initialize_session(harness, protocol)
    pending = yield from harness.post([_WAIT_CALL], headers).fork()
    yield from started.wait()
    assert (yield from harness.request("DELETE", None, headers)).status == 204
    yield from interrupted.wait()
    assert (yield from pending.join()).status == 404


@testing.effect
def test_should_preserve_the_june_wire_transcript_when_requests_use_stdio():
    """McpServer / should preserve the June wire transcript when requests use stdio"""
    harness = yield from stdio_harness(P.v2025_06_18)
    yield from harness.send(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "TestClient", "version": "1.0.0"},
            },
        }
    )
    assert (yield from harness.receive()) == {
        "jsonrpc": "2.0",
        "id": 0,
        "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"completions": {}, "logging": {}},
            "serverInfo": {"name": "test-server", "version": "1.0.0"},
        },
    }
    yield from harness.send({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}})
    assert (yield from harness.receive()) == {"jsonrpc": "2.0", "id": 1, "result": {}}


@testing.effect
def test_a_finished_request_leaves_no_event_stream_on_its_session():
    """Not an Effect title (its streams are RPC clients it drops when they
    end): a long session must not keep one stream per request it served."""
    protocol = P.v2025_03_26
    servers: list[M.McpServerService] = []
    registration = M.McpServer().map(servers.append)
    harness = yield from http_harness(server_layer("Streams", (protocol,), registration))
    headers = yield from initialize_session(harness, protocol)
    ping: dict[str, Any] = {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}}
    yield from read_message((yield from harness.post(ping, headers)))
    yield from read_message((yield from harness.post([ping], headers)))
    peers = list(servers[0]._peers.values())  # pyright: ignore[reportPrivateUsage]
    assert [cast("Any", peer).streams for peer in peers] == [[]]


@testing.effect
def test_a_tools_partial_annotations_list_the_hints_they_leave_out():
    """Not an Effect title; Effect's ``ToolAnnotations`` default each hint, so
    a tool registered directly lists all four from 2025-06-18 on, title kept."""

    @fx.gen
    def registration():
        tool: Any = {
            "name": "Partial",
            "title": "T",
            "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True, "title": "A"},
        }
        yield from _blocking_tool_entry(tool)

    harness = yield from stdio_harness(P.v2025_06_18, None, registration)
    yield from harness.initialize()
    reply = yield from harness.send_request("tools/list")
    assert reply["result"]["tools"][0]["annotations"] == {
        "title": "A",
        "readOnlyHint": True,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }


@testing.effect
def test_a_requests_own_progress_has_no_message_on_2024_11_05():
    """Not an Effect title; Effect under the same request sends ``message``
    from 2025-03-26 on and drops it on 2024-11-05."""

    @fx.gen
    def registration():
        server = yield from M.McpServer()
        progress: MS.JsonObject = {"progressToken": "p", "progress": 1, "total": 2, "message": "m"}

        def report(_: object) -> fx.Effect[Any]:
            return server.notify("notifications/progress", progress).as_({"content": []})

        yield from _blocking_tool("Report", report)

    for protocol, expected in (
        (P.v2024_11_05, {"progressToken": "p", "progress": 1, "total": 2}),
        (
            P.v2025_03_26,
            {"progressToken": "p", "progress": 1, "total": 2, "message": "m"},
        ),
    ):
        harness = yield from http_harness(server_layer("Progress", (protocol,), registration))
        headers = yield from initialize_session(harness, protocol)
        response = yield from harness.post(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "Report", "arguments": {}, "_meta": {"progressToken": "p"}},
            },
            headers,
        )
        reader = yield from sse_reader(response)
        assert (yield from reader.take())["params"] == expected


# --- a session's event streams ----------------------------------------------------------------


def _session_stream_server(progressed: list[int]) -> fx.Effect[None, Any, M.McpServer]:
    @fx.gen
    def run():
        server = yield from M.McpServer()

        def chatty(_: object) -> fx.Effect[Any]:
            @fx.gen
            def report():
                for index in range(100):
                    yield from server.notify(
                        "notifications/progress", {"progressToken": "p", "progress": index}
                    )
                    progressed.append(index)
                return cast("Any", {"content": []})

            return report

        tool: Any = {"name": "Chatty", "inputSchema": {"type": "object"}}
        yield from server.add_tool(ToolEntry(tool, Context.empty(), chatty))

    return run


@testing.effect
def test_a_session_request_waits_for_a_reader_that_stopped_reading_its_stream():
    """Effect's 16-message stream buffer holds for a session's POST too: under
    Node, a tool reporting progress on an unread body stops at 16."""
    progressed: list[int] = []
    app = server_layer(
        "Backpressure", (P.v2025_11_25,), _session_stream_server(progressed), mode="server"
    )
    harness = yield from http_harness(app)
    headers = yield from initialize_session(harness, P.v2025_11_25)
    yield from harness.post(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "Chatty", "arguments": {}, "_meta": {"progressToken": "p"}},
        },
        headers,
    )
    for _ in range(50):
        yield from fx.yield_now()
    assert 16 <= len(progressed) <= 18


@testing.effect
def test_a_session_stream_nobody_reads_holds_up_no_other_stream_of_the_session():
    """Effect delivers a broadcast to each POST on its own, so one stalled
    stream costs the others nothing."""
    never_answered = Deferred[None]()
    servers: list[M.McpServerService] = []

    def announcing(_: object) -> fx.Effect[Any]:
        @fx.gen
        def run():
            yield from servers[0].notify(
                "notifications/progress", {"progressToken": "p", "progress": 1}
            )
            yield from never_answered.wait()
            return cast("Any", {"content": []})

        return run

    @fx.gen
    def registrations():
        yield from _session_stream_server([])
        server = yield from M.McpServer()
        servers.append(server)
        tool: Any = {"name": "Announcing", "inputSchema": {"type": "object"}}
        yield from server.add_tool(ToolEntry(tool, Context.empty(), announcing))

    app = server_layer("Backpressure", (P.v2025_11_25,), registrations, mode="server")
    harness = yield from http_harness(app)
    headers = yield from initialize_session(harness, P.v2025_11_25)

    def call(id: int, name: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": id,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}, "_meta": {"progressToken": "p"}},
        }

    yield from harness.post(call(2, "Chatty"), headers)
    for _ in range(50):
        yield from fx.yield_now()
    response = yield from harness.post(call(3, "Announcing"), headers)
    stream = yield from sse_reader(response)
    assert (yield from stream.take())["method"] == "notifications/progress"
    yield from servers[0].notify("notifications/tools/list_changed")
    message = yield from stream.take().timeout("1 second")
    assert message["method"] == "notifications/tools/list_changed"
    yield from never_answered.succeed(None)


@testing.effect
def test_should_exit_successfully_when_stdin_closes_after_initialization():
    """McpServer / stdio / should exit successfully when stdin closes after initialization"""
    harness = yield from stdio_harness(P.v2025_06_18)
    yield from harness.initialize()
    yield from harness.close
    assert default_teardown((yield from harness.fiber.await_exit())) == 0


@testing.effect
def test_a_dead_stdio_writer_ends_the_server():
    """Otherwise every writer waits on the bounded output for good."""
    stdin = Queue[bytes, Done]()
    served = M.run_stdio(name="s", version="1", protocols=(P.v2025_11_25,)).pipe(
        fx.provide_service(M.McpServer, (yield from M.make()))
    )

    def write(_: object) -> fx.Effect[None]:
        return fx.die(OSError("the pipe broke"))

    def dying_output(*, end_on_done: bool = False) -> Any:
        return sink.for_each(write)

    fiber = yield from served.pipe(
        fx.provide(stdio.layer_test(stdin=stream.from_queue(stdin), stdout=dying_output))
    ).fork_scoped()
    line = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    yield from stdin.offer((json.dumps(line) + "\n").encode())
    for _ in range(100):
        yield from fx.yield_now()
    assert fiber.poll_unsafe() is not None


def _stdio_writing(
    write: Callable[[object], fx.Effect[None, PlatformError]], *lines: dict[str, Any]
) -> fx.layer.Layer[stdio.Stdio]:
    """Standard input of ``lines``, left open, and an output ``write`` is given."""

    def output(*, end_on_done: bool = False) -> stdio.Output:
        return cast("stdio.Output", sink.for_each(write))

    return stdio.layer_test(
        stdin=stream.make(b"".join(map(_line, lines))).concat(stream.never), stdout=output
    )


_STDOUT_FAILED = system_error("WriteZero", module="Stdio", method="stdout")


def _output_to(
    write: Callable[[Any], fx.Effect[None, PlatformError]],
) -> Callable[..., stdio.Output]:
    def output(*, end_on_done: bool = False) -> stdio.Output:
        return cast("stdio.Output", sink.for_each(write))

    return output


def _session(
    registrations: fx.layer.Layer[Any, Any, Any] | None = None,
) -> fx.Effect[None, Any, M.McpServer | stdio.Stdio]:
    return M.run_stdio(
        name="TestServer",
        version="1.0.0",
        protocols=[P.v2025_06_18],
        registrations=registrations,
    )


@testing.effect
def test_should_complete_run_stdio_after_the_final_write():
    """McpServer / stdio / stdio sessions / should complete runStdio after the final write (Effect main, #12145)"""  # noqa: E501
    write_started = Deferred[None]()
    finish_write = Deferred[None]()
    written: list[object] = []

    def write(chunk: Any) -> fx.Effect[None]:
        answered = fx.sync(lambda: written.append(json.loads(chunk)["id"]))
        return write_started.succeed(None).and_then(finish_write.wait()).and_then(answered)

    io = stdio.layer_test(
        stdin=stream.make(_line(_INITIALIZE_2025_06_18)), stdout=_output_to(write)
    )
    session = yield from _session().pipe(fx.provide(M.layer)).pipe(fx.provide(io)).fork_scoped()
    yield from write_started.wait()
    for _ in range(50):
        yield from fx.yield_now()
    assert session.poll_unsafe() is None
    yield from finish_write.succeed(None)
    yield from session.join()
    assert written == [1]


@fx.gen
def _stalled():
    """A session whose first write is stalled, with more replies than the output queue holds,
    and the outcome that write waits for."""
    write_started = Deferred[None]()
    written = Deferred[None, PlatformError]()

    def write(_: object) -> fx.Effect[None, PlatformError]:
        return write_started.succeed(None).and_then(written.wait())

    pings = [{"jsonrpc": "2.0", "id": id, "method": "ping"} for id in range(2, 22)]
    io = _stdio_writing(write, _INITIALIZE_2025_06_18, *pings)
    session = yield from _session().pipe(fx.provide(M.layer)).pipe(fx.provide(io)).fork_scoped()
    yield from write_started.wait()
    for _ in range(50):
        yield from fx.yield_now()
    return session, written


@testing.effect
def test_should_fail_run_stdio_with_the_stdout_error_when_replies_are_blocked():
    """McpServer / stdio / stdio sessions / should fail runStdio with the stdout error when replies are blocked (Effect main, #12145)"""  # noqa: E501
    session, written = yield from _stalled
    yield from written.fail(_STDOUT_FAILED)
    assert (yield from session.join().flip()) is _STDOUT_FAILED


@testing.effect
def test_should_finish_interrupting_run_stdio_when_stdout_has_stalled():
    """McpServer / stdio / stdio sessions / should finish interrupting runStdio when stdout has stalled (Effect main, #12145)"""  # noqa: E501
    session, _ = yield from _stalled
    yield from session.interrupt()
    assert session.poll_unsafe() is not None


@testing.effect
def test_should_complete_run_stdio_sessions_independently_when_they_share_a_registry():
    """McpServer / stdio / stdio sessions / should complete runStdio sessions independently when they share a registry (Effect main, #12145)"""  # noqa: E501
    server = yield from M.make()

    @fx.gen
    def start():
        stdin = Queue[bytes, Done]()
        replies = Queue[object]()

        def write(chunk: Any) -> fx.Effect[None]:
            return replies.offer(json.loads(chunk)["id"]).as_void()

        io = stdio.layer_test(stdin=stream.from_queue(stdin), stdout=_output_to(write))
        served = _session().pipe(fx.provide_service(M.McpServer, server))
        fiber = yield from served.pipe(fx.provide(io)).fork_scoped()
        yield from stdin.offer(_line(_INITIALIZE_2025_06_18))
        assert (yield from replies.take()) == 1
        return stdin, replies, fiber

    first_stdin, _, first = yield from start
    second_stdin, second_replies, second = yield from start
    yield from first_stdin.end()
    yield from first.join()
    yield from second_stdin.offer(_line({"jsonrpc": "2.0", "id": 2, "method": "ping"}))
    assert (yield from second_replies.take()) == 2
    yield from second_stdin.end()
    yield from second.join()


_READ_SHARED: list[dict[str, Any]] = [
    _INITIALIZE_2025_06_18,
    _INITIALIZED,
    {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "resources/read",
        "params": {"uri": "file:///shared.txt"},
    },
]


@testing.effect
def test_should_build_run_stdio_registrations_once_per_registry_and_retry_a_failed_build():
    """McpServer / stdio / stdio sessions / should build runStdio registrations once per registry and retry a failed build (Effect main, #12145)"""  # noqa: E501
    events: list[str] = []
    attempts = itertools.count(1)

    def record(event: str) -> fx.Effect[None]:
        return fx.sync(lambda: events.append(event))

    @fx.gen
    def register():
        attempt = next(attempts)
        yield from fx.log("registering")
        yield from fx.add_finalizer(lambda _: record(f"released {attempt}"))
        if attempt == 1:
            yield from fx.fail("registration failed")
        yield from M.register_resource(
            uri="file:///shared.txt",
            name="shared",
            content=record(f"read {attempt}").as_("shared"),
        )

    registrations = layer.effect_discard(register).pipe(layer.provide(M.layer))
    session = _session(registrations).pipe(
        fx.provide(stdio.layer_test(stdin=stream.make(b"".join(map(_line, _READ_SHARED)))))
    )

    @fx.gen
    def sessions():
        assert (yield from session.flip()) == "registration failed"
        yield from session
        yield from session

    yield from sessions.pipe(fx.provide(M.layer))
    assert events == ["released 1", "read 2", "read 2", "released 2"]
    # stdout is reserved for protocol messages
    assert (yield from testing.log_lines) == []


@testing.effect
def test_layer_stdio_registrations_log_to_standard_error():
    """Not an Effect title: ``McpServer.layerStdio`` sets ``LogToStderr`` for its
    ``registrations`` too, as standard output is the protocol's."""
    registrations = layer.effect_discard(M.McpServer().and_then(fx.log("registering")))
    io = stdio.layer_test(stdin=stream.never)
    yield from (
        M.layer_stdio(name="s", version="1", protocols=[P.v2025_06_18], registrations=registrations)
        .pipe(layer.provide(io))
        .build()
    )
    assert (yield from testing.log_lines) == []
    assert "registering" in "\n".join(map(str, (yield from testing.error_lines)))


@testing.effect
def test_a_line_that_is_not_utf_8_gets_a_parse_error_and_the_next_line_is_served():
    """Not an Effect title: #12097 rejects such a line in the NDJSON parser under
    ``McpServer.layerStdio``. It was read with U+FFFD in place of the bytes."""
    harness = yield from stdio_harness(P.v2025_06_18)
    yield from harness.initialize()
    yield from harness.send_chunk(b'{"jsonrpc":"2.0","id":"caf\xe9","method":"ping"}\n')
    assert (yield from harness.take_message) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
    # A character split across two chunks is one character.
    yield from harness.send_chunk(b'{"jsonrpc":"2.0","id":"caf\xc3')
    yield from harness.send_chunk(b'\xa9","method":"ping"}\n')
    assert (yield from harness.receive())["id"] == "café"


def _failing_write(_: object) -> fx.Effect[None, PlatformError]:
    return fx.fail(_STDOUT_FAILED)


@pytest.mark.parametrize(
    ("io", "why"),
    [
        (_stdio_writing(_failing_write, _INITIALIZE_2025_06_18), "WriteZero: Stdio.stdout"),
        (
            stdio.layer_test(
                stdin=stream.fail(system_error("Unknown", module="Stdio", method="stdin"))
            ),
            "Unknown: Stdio.stdin",
        ),
    ],
    ids=["stdout", "stdin"],
)
@testing.effect
def test_layer_stdio_logs_why_its_input_or_output_failed_and_exits_1(
    io: fx.layer.Layer[stdio.Stdio], why: str
):
    """Not an Effect title: the changeset of #12145 says so of stdout. The interruption that
    ends the launched layer would hide why it ended."""
    served = M.layer_stdio(name="s", version="1", protocols=[P.v2025_06_18]).pipe(
        fx.layer.provide(io)
    )
    server = yield from served.launch().fork_scoped()
    assert default_teardown((yield from server.await_exit())) == 1
    assert why in "\n".join(map(str, (yield from testing.error_lines)))


@testing.effect
def test_the_direct_service_has_no_client_to_ask():
    """``McpServer.callTool`` and ``getPrompt`` outside a request: Effect's "Client
    input is not supported by this MCP protocol"."""
    server = yield from M.make()
    outcome: Any = MS.InputRequired(request_state="s")
    tool: Any = {"name": "T", "inputSchema": {"type": "object"}}
    yield from server.add_tool(ToolEntry(tool, Context.empty(), lambda _: fx.succeed(outcome)))
    yield from server.add_prompt(
        PromptEntry({"name": "P"}, Context.empty(), {}, lambda _: fx.succeed(outcome))
    )
    called = yield from _direct(server.call_tool({"name": "T", "arguments": {}})).flip()
    assert isinstance(called, MS.InvalidParams)
    assert called.message == "Client input is not supported by this MCP protocol"
    prompted = yield from _direct(server.get_prompt_result("P", {})).flip()
    assert isinstance(prompted, MS.InvalidParams)
    assert prompted.message == "Client input is not supported by this MCP protocol"


@testing.effect
def test_reads_string_and_byte_content_with_the_registered_mime_type():
    """McpServer / resources / reads string and byte content with the registered MIME type"""
    data = bytes([1, 2, 3])
    registrations = fx.layer.merge(
        M.resource(
            uri="test://app",
            name="app",
            mime_type="text/html;profile=mcp-app",
            content=fx.succeed("<p>app</p>"),
        ),
        M.resource_template(
            M.uri_template("test://bytes/", S.String),
            name="bytes",
            mime_type="application/octet-stream",
            content=lambda _uri, _name: fx.succeed(data),
        ),
        M.resource(uri="test://plain", name="plain", content=fx.succeed("plain")),
        M.resource(
            uri="test://result",
            name="result",
            mime_type="text/plain",
            content=fx.succeed(
                MS.ReadResourceResult(contents=[{"uri": "test://result#part", "text": "part"}])
            ),
        ),
    )
    client = yield from mcp_test.make_client(registrations, protocols=(P.v2025_11_25,))

    def read(uri: str) -> fx.Effect[list[Any], Any]:
        return client.read_resource({"uri": uri}).map(lambda result: list(result["contents"]))

    assert (yield from read("test://app")) == [
        {"uri": "test://app", "mimeType": "text/html;profile=mcp-app", "text": "<p>app</p>"}
    ]
    assert (yield from read("test://bytes/data")) == [
        {"uri": "test://bytes/data", "mimeType": "application/octet-stream", "blob": "AQID"}
    ]
    assert (yield from read("test://plain")) == [{"uri": "test://plain", "text": "plain"}]
    # A full result is the handler's own answer and is returned as is.
    assert (yield from read("test://result")) == [{"uri": "test://result#part", "text": "part"}]


@testing.effect
def test_drops_progress_queued_on_stdout_after_its_request_is_cancelled():
    """(pyfect) The stdio form of ``drops queued progress after cancellation but preserves
    background progress``: the progress waits in the bounded output queue behind a write the
    client is not reading, and is dropped once its request is cancelled."""
    blocked = Deferred[None]()
    release = Deferred[None]()
    queued = Deferred[None]()
    cancelled = Deferred[None]()

    def before_write(message: dict[str, Any]) -> fx.Effect[None]:
        if message.get("method") == "notifications/message":
            return blocked.succeed(None).and_then(release.wait())
        return fx.void

    server = yield from M.make()

    def handle(_: object) -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def run():
            progress: MS.JsonObject = {"progressToken": "request", "progress": 1}
            yield from server.notify("notifications/progress", progress).fork(
                start_immediately=True
            )
            yield from queued.succeed(None)
            return (yield from fx.never)

        return run.ensuring(cancelled.succeed(None).as_void())

    yield from server.add_tool(
        ToolEntry({"name": "Progress", "inputSchema": {"type": "object"}}, Context.empty(), handle)
    )
    harness = yield from stdio_harness(P.v2025_11_25, server=server, before_write=before_write)
    yield from harness.initialize()
    yield from harness.send_request("ping")  # notifications/initialized is read
    yield from server.notify(
        "notifications/message", {"level": "error", "data": "blocked"}
    ).fork_scoped(start_immediately=True)
    yield from blocked.wait()
    yield from harness.send(
        {
            "jsonrpc": "2.0",
            "id": "work",
            "method": "tools/call",
            "params": {"name": "Progress", "_meta": {"progressToken": "request"}},
        }
    )
    yield from queued.wait()
    yield from harness.send_notification("notifications/cancelled", {"requestId": "work"})
    yield from cancelled.wait()
    yield from release.succeed(None)
    yield from server.notify(
        "notifications/progress", {"progressToken": "background", "progress": 1}
    )
    assert (yield from harness.receive())["method"] == "notifications/message"
    background = yield from harness.receive()
    assert background["params"] == {"progressToken": "background", "progress": 1}
    assert (yield from harness.stdout.size()) == 0


def _initialize_line(id: int) -> bytes:
    request = {
        "jsonrpc": "2.0",
        "id": id,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "TestClient", "version": "1.0.0"},
        },
    }
    return (json.dumps(request) + "\n").encode()


@testing.effect
def test_should_give_each_layer_stdio_server_its_own_protocol_in_one_layer_graph():
    """McpServer / stdio / should give each layerStdio server its own protocol in one layer graph"""

    def make_stdio(id: int, out: Queue[str]) -> fx.layer.Layer[stdio.Stdio]:
        def output(*, end_on_done: bool = False) -> stdio.Output:
            def write(chunk: str | bytes) -> fx.Effect[None]:
                return out.offer(chunk.decode() if isinstance(chunk, bytes) else chunk).as_void()

            return cast("stdio.Output", sink.for_each(write))

        return stdio.layer_test(
            stdin=stream.make(_initialize_line(id)).concat(stream.never), stdout=output
        )

    def server(name: str) -> fx.layer.Layer[M.McpServer, Any, stdio.Stdio]:
        return M.layer_stdio(name=name, version="1.0.0", protocols=[P.v2025_11_25])

    stdout_a = yield from Queue[str].unbounded()
    stdout_b = yield from Queue[str].unbounded()
    yield from fx.layer.merge(
        server("A").pipe(fx.layer.provide(make_stdio(1, stdout_a))),
        server("B").pipe(fx.layer.provide(make_stdio(2, stdout_b))),
    ).build()
    response_a = json.loads((yield from stdout_a.take()))
    response_b = json.loads((yield from stdout_b.take()))
    assert response_a["id"] == 1
    assert response_a["result"]["serverInfo"]["name"] == "A"
    assert response_b["id"] == 2
    assert response_b["result"]["serverInfo"]["name"] == "B"


@testing.effect
def test_should_skip_blank_lines_answer_malformed_and_invalid_lines_and_initialize():
    """McpServer / stdio / should skip blank lines, answer malformed and invalid lines with errors and initialize from the same chunk (the jsonrpc 1.0 line from Effect main, #12097)"""  # noqa: E501
    out = yield from Queue[str].unbounded()

    def output(*, end_on_done: bool = False) -> stdio.Output:
        def write(chunk: str | bytes) -> fx.Effect[None]:
            return out.offer(chunk.decode() if isinstance(chunk, bytes) else chunk).as_void()

        return cast("stdio.Output", sink.for_each(write))

    yield from (
        M.layer_stdio(name="A", version="1.0.0", protocols=[P.v2025_11_25])
        .pipe(
            fx.layer.provide(
                stdio.layer_test(
                    stdin=stream.make(
                        b' \t\n{\n{"id":5}\n{"jsonrpc":"1.0","id":6,"method":"ping"}\n'
                        + _initialize_line(1)
                    ).concat(stream.never),
                    stdout=output,
                )
            )
        )
        .build()
    )
    assert json.loads((yield from out.take())) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
    invalid_request = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid Request"},
    }
    assert json.loads((yield from out.take())) == invalid_request
    assert json.loads((yield from out.take())) == invalid_request
    response = json.loads((yield from out.take()))
    assert response["id"] == 1
    assert response["result"] is not None


@testing.effect
def test_should_answer_a_line_over_max_buffer_size_and_continue_with_the_next_line():
    """McpServer / stdio / should answer a line over maxBufferSize with a parse error and continue with the next line (Effect main, #12097)"""  # noqa: E501
    harness = yield from stdio_harness(P.v2025_06_18, max_buffer_size=256)
    yield from harness.initialize()
    start = b'{"jsonrpc":"2.0","id":2,"method":"ping","params":{"pad":"'
    yield from harness.send_chunk(start + b"a" * 200)
    yield from harness.send_chunk(b"b" * 200 + b'"}}\n')
    assert (yield from harness.take_message) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
    assert (yield from harness.send_request("ping"))["result"] == {}


class _Ok(TypedDict):
    ok: bool


_MODEL_OUTPUT_IMAGE = b"\x01\x02\x03"
_MODEL_OUTPUT_URL = "https://example.com/report.png"
_MODEL_OUTPUT_TOOL = T.make(
    "ModelOutputTool",
    success=S.Struct(_Ok),
    to_model_output=lambda _: [
        Pr.TextPart(text="Captured"),
        Pr.FilePart(media_type="image/png", data=_MODEL_OUTPUT_IMAGE),
        Pr.FilePart(media_type="audio/wav", file_name="clip.wav", data="BAUG"),
        Pr.FilePart(media_type="image/png", data=url.parse(_MODEL_OUTPUT_URL)),
        Pr.FilePart(media_type="application/pdf", file_name="doc.pdf", data=b"\x07\x08\x09"),
    ],
)
_QUOTED_MODEL_OUTPUT_TOOL = T.make(
    "QuotedModelOutputTool",
    success=S.String,
    to_model_output=lambda value: [Pr.TextPart(text=json.dumps(value))],
)
_MODEL_OUTPUT_KIT = K.make(_MODEL_OUTPUT_TOOL, _QUOTED_MODEL_OUTPUT_TOOL)
_MODEL_OUTPUT_LAYER = M.toolkit(_MODEL_OUTPUT_KIT).pipe(
    fx.provide(
        _MODEL_OUTPUT_KIT.to_layer(
            _MODEL_OUTPUT_TOOL.handler(lambda _, __: fx.succeed(_Ok(ok=True))),
            _QUOTED_MODEL_OUTPUT_TOOL.handler(lambda _, __: fx.succeed("hello")),
        )
    )
)


@testing.effect
def test_uses_to_model_output_parts_as_content_while_preserving_structured_content():
    """McpServer / registerToolkit / uses toModelOutput parts as tool result content while preserving structuredContent"""  # noqa: E501
    client = yield from mcp_test.make_client(_MODEL_OUTPUT_LAYER, protocols=[P.v2026_07_28])

    result = yield from client.call_tool({"name": "ModelOutputTool", "arguments": {}})

    assert result.get("isError") is False
    assert result.get("structuredContent") == {"ok": True}
    assert result["content"] == [
        {"type": "text", "text": "Captured"},
        {"type": "image", "data": "AQID", "mimeType": "image/png"},
        {"type": "audio", "data": "BAUG", "mimeType": "audio/wav"},
        {
            "type": "resource_link",
            "uri": _MODEL_OUTPUT_URL,
            "name": _MODEL_OUTPUT_URL,
            "mimeType": "image/png",
        },
        {"type": "text", "text": "[application/pdf doc.pdf omitted]"},
    ]

    quoted = yield from client.call_tool({"name": "QuotedModelOutputTool", "arguments": {}})
    assert "structuredContent" not in quoted
    assert quoted["content"] == [{"type": "text", "text": '"hello"'}]


@testing.effect
def test_downgrades_unsupported_to_model_output_blocks_to_text_on_2024_11_05():
    """McpServer / registerToolkit / downgrades unsupported toModelOutput blocks to text on 2024-11-05"""  # noqa: E501
    client = yield from mcp_test.make_client(_MODEL_OUTPUT_LAYER, protocols=[P.v2024_11_05])

    result = yield from client.call_tool({"name": "ModelOutputTool", "arguments": {}})

    assert result.get("isError") is False
    assert "structuredContent" not in result
    assert result["content"] == [
        {"type": "text", "text": "Captured"},
        {"type": "image", "data": "AQID", "mimeType": "image/png"},
        {"type": "text", "text": "[audio/wav clip.wav omitted]"},
        {"type": "text", "text": _MODEL_OUTPUT_URL},
        {"type": "text", "text": "[application/pdf doc.pdf omitted]"},
    ]
