"""Ports of Effect's ``test/ai/McpServer/McpTest.test.ts``: ``mcp_test.make_client``,
an in-memory client of a server built from registration layers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, ClassVar, TypedDict, cast

import pytest

import pyfect as fx
from pyfect import layer, testing
from pyfect import schema as S
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_schema as MS
from pyfect.ai import mcp_server as M
from pyfect.ai import mcp_test
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K
from pyfect.ai._mcp.core import PromptEntry
from pyfect.context import Context, Tag
from pyfect.errors import IllegalArgumentError
from pyfect.layer import provide

from ._held_scheduler import held_scheduler


class CurrentUser(Tag[str], key="test/McpTest/CurrentUser"):
    pass


@dataclass(eq=False)
class Unauthorized(MS.McpError):
    _tag: ClassVar[str] = "Unauthorized"
    CODE: ClassVar[int] = -32001


# The tool depends on a user service discharged by middleware and on the
# transport built-in ``McpServerClient``, so a call proves both are supplied.
WhoAmI = T.make("WhoAmI", success=S.String, dependencies=[CurrentUser, MS.McpServerClient])
WHO_AM_I = K.make(WhoAmI)


@fx.fn
def _who_am_i(_: object, __: object):
    user = yield from CurrentUser()
    client = yield from MS.McpServerClient()
    return f"{user}@{client.protocol_version}"


HANDLERS = WHO_AM_I.to_layer(WhoAmI.handler(_who_am_i))
GREETING = M.resource(uri="test://greeting", name="greeting", content=fx.succeed("hello"))


@testing.effect
def test_calls_tools_over_a_negotiated_session():
    """McpTest / calls tools over a negotiated session"""
    auth = M.middleware(
        lambda effect, _: effect.pipe(fx.provide_service(CurrentUser, "alice")),
        provides=CurrentUser,
    )
    registrations = M.toolkit(WHO_AM_I).pipe(provide(auth.layer)).pipe(provide(HANDLERS))
    client = yield from mcp_test.make_client(registrations, protocols=(P.v2025_11_25,))

    assert client.protocol_version == "2025-11-25"
    tools = yield from client.list_tools()
    assert [tool["name"] for tool in tools["tools"]] == ["WhoAmI"]
    result = yield from client.call_tool({"name": "WhoAmI"})
    assert result["content"] == [{"type": "text", "text": "alice@2025-11-25"}]


@testing.effect
def test_fails_with_the_mcp_error_a_middleware_returns():
    """McpTest / fails with the MCP error a middleware returns"""
    reject = M.middleware(
        lambda _, __: fx.fail(Unauthorized("Unauthorized")),
        provides=CurrentUser,
    )
    registrations = M.toolkit(WHO_AM_I).pipe(provide(reject.layer)).pipe(provide(HANDLERS))
    client = yield from mcp_test.make_client(registrations, protocols=(P.v2025_11_25,))

    error = yield from client.call_tool({"name": "WhoAmI"}).flip()
    assert isinstance(error, MS.McpError)
    assert (error.code, error.message) == (-32001, "Unauthorized")


@testing.effect
def test_delivers_server_notifications():
    """McpTest / delivers server notifications"""
    client = yield from mcp_test.make_client(GREETING, protocols=(P.v2025_11_25,))

    yield from client.subscribe({"uri": "test://greeting"})
    yield from client.server.notify("notifications/resources/updated", {"uri": "test://greeting"})
    notification = yield from client.notifications.take()
    assert notification.method == "notifications/resources/updated"
    assert notification.payload["uri"] == "test://greeting"


@testing.effect
def test_excludes_notifications_emitted_before_the_handshake():
    """McpTest / excludes notifications emitted before the handshake"""
    held = yield from held_scheduler()
    # The registration's list change goes out only after the handshake.
    registrations = GREETING.pipe(provide(layer.succeed(fx.CurrentScheduler, held)))
    client = yield from mcp_test.make_client(registrations, protocols=(P.v2025_11_25,))
    yield from held.release

    yield from client.subscribe({"uri": "test://greeting"})
    yield from client.server.notify("notifications/resources/updated", {"uri": "test://greeting"})
    notification = yield from client.notifications.take()
    assert notification.method == "notifications/resources/updated"


@testing.effect
def test_rejects_server_to_client_requests_with_method_not_found():
    """McpTest / rejects server-to-client requests with method not found"""
    roots = T.make("Roots", success=S.String, dependencies=[MS.McpServerClient])
    kit = K.make(roots)

    @fx.fn
    def list_roots(_: object, __: object):
        server = yield from MS.McpServerClient()
        client = yield from server.get_client

        def failed(error: Any) -> str:
            assert isinstance(error, MS.McpReverseOperationError)
            cause = cast("dict[str, Any]", error.cause)
            return f"{type(error).__name__} {cause['code']} {cause['message']}"

        return (
            yield from client.list_roots().match(
                on_success=lambda _: "listed roots", on_failure=failed
            )
        )

    registrations = M.toolkit(kit).pipe(provide(kit.to_layer(roots.handler(list_roots))))
    # Advertise roots so the server sends the request instead of refusing it itself.
    client = yield from mcp_test.make_client(
        registrations, protocols=(P.v2025_11_25,), client_capabilities={"roots": {}}
    )

    result = yield from client.call_tool({"name": "Roots"})
    assert result["content"] == [
        {"type": "text", "text": "McpReverseOperationError -32601 Method not found: roots/list"}
    ]


@testing.effect
def test_rejects_a_protocol_version_outside_the_protocols():
    """(pyfect) ``make_client`` fails with ``IllegalArgumentError`` for a
    ``protocol_version`` that is not among ``protocols``, as Effect does."""
    error = yield from mcp_test.make_client(
        GREETING, protocols=(P.v2025_11_25,), protocol_version="2025-06-18"
    ).flip()
    assert isinstance(error, IllegalArgumentError)
    assert str(error) == "MCP protocol 2025-06-18 is not in the configured protocols"


@testing.effect
def test_sends_request_metadata_on_the_stateless_revision():
    """(pyfect) A 2026-07-28 client has no handshake: each request carries
    the client's ``_meta``, so a tool sees the client info."""
    client = yield from mcp_test.make_client(GREETING, protocols=(P.v2026_07_28,))
    assert client.protocol_version == "2026-07-28"
    result = yield from client.read_resource({"uri": "test://greeting"})
    assert result["contents"] == [{"uri": "test://greeting", "text": "hello"}]


class ConfirmParams(TypedDict):
    pause: bool


def _resumed(context: MS.RequestContext) -> str | None:
    """What a handler answers once the client has sent its roots, ``None`` before that."""
    if context.request_state is None or "roots" not in (context.input_responses or {}):
        return None
    roots = json.dumps((context.input_responses or {})["roots"], separators=(",", ":"))
    return f"resumed:{context.request_state}:{roots}"


_ROOTS: dict[str, Any] = {"roots": {"roots": [{"uri": "file:///workspace"}]}}


@testing.effect
def test_pauses_and_resumes_a_tool_call_that_requires_input():
    """McpTest / pauses and resumes a 2026-07-28 tool call that requires input (Effect main, #11561)"""  # noqa: E501
    confirm = T.make(
        "Confirm",
        parameters=S.Struct(ConfirmParams),
        success=S.String,
        failure=MS.INPUT_REQUIRED,
        dependencies=[MS.McpRequestContext],
    )

    @fx.fn
    def handle(params: ConfirmParams, _: object):
        context = yield from MS.McpRequestContext()
        if not params["pause"]:
            return "ok"
        resumed = _resumed(context)
        if resumed is not None:
            return resumed
        requests: dict[str, MS.McpInputRequest] = {"roots": {"method": "roots/list"}}
        return (
            yield from fx.fail(MS.InputRequired(input_requests=requests, request_state="step-1"))
        )

    kit = K.make(confirm)
    client = yield from mcp_test.make_client(
        M.toolkit(kit).pipe(provide(kit.to_layer(confirm.handler(handle)))),
        protocols=(P.v2026_07_28,),
        client_capabilities={"roots": {}},
    )
    assert client.protocol_version == "2026-07-28"
    completed = yield from client.call_tool({"name": "Confirm", "arguments": {"pause": False}})
    assert completed["content"] == [{"type": "text", "text": "ok"}]

    paused = yield from client.call_tool({"name": "Confirm", "arguments": {"pause": True}}).flip()
    assert isinstance(paused, MS.InputRequired)
    assert paused.request_state == "step-1"
    assert paused.input_requests == {"roots": {"method": "roots/list"}}

    resumed = yield from client.call_tool(
        {
            "name": "Confirm",
            "arguments": {"pause": True},
            "requestState": "step-1",
            "inputResponses": _ROOTS,
        }
    )
    text = 'resumed:step-1:{"roots":[{"uri":"file:///workspace"}]}'
    assert resumed["content"] == [{"type": "text", "text": text}]


@testing.effect
def test_pauses_and_resumes_a_prompt_that_requires_input():
    """McpTest / pauses and resumes a 2026-07-28 prompt that requires input (Effect main, #11561)"""
    client = yield from mcp_test.make_client(
        layer.empty, protocols=(P.v2026_07_28,), client_capabilities={"roots": {}}
    )

    def answer(context: MS.RequestContext) -> Any:
        resumed = _resumed(context)
        if resumed is None:
            return MS.InputRequired(
                input_requests={"roots": {"method": "roots/list"}}, request_state="prompt-step-1"
            )
        return {"messages": [{"role": "user", "content": {"type": "text", "text": resumed}}]}

    yield from client.server.add_prompt(
        PromptEntry(
            {"name": "ConfirmPrompt"},
            Context.empty(),
            {},
            lambda _: MS.McpRequestContext().map(answer),
        )
    )
    paused = yield from client.get_prompt({"name": "ConfirmPrompt"}).flip()
    assert isinstance(paused, MS.InputRequired)
    assert paused.request_state == "prompt-step-1"
    assert paused.input_requests == {"roots": {"method": "roots/list"}}

    resumed = yield from client.get_prompt(
        {"name": "ConfirmPrompt", "requestState": "prompt-step-1", "inputResponses": _ROOTS}
    )
    text = 'resumed:prompt-step-1:{"roots":[{"uri":"file:///workspace"}]}'
    assert resumed["messages"] == [{"role": "user", "content": {"type": "text", "text": text}}]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"input_requests": {"go": {"method": "nope"}}},
        {"input_requests": {"go": {"method": "elicitation/create"}}},
        {"input_requests": {"go": {"method": "roots/list", "params": "x"}}},
        {"request_state": 1},
    ],
)
def test_an_invalid_input_required_raises_where_it_is_made(fields: dict[str, Any]):
    """Not an Effect title: ``McpSchema.InputRequired`` is a ``Schema.TaggedClass``, whose
    constructor validates its fields."""
    with pytest.raises(S.SchemaError):
        MS.InputRequired(**fields)
