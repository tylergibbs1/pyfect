"""Ports of the ``toolSource`` titles of Effect's
``test/ai/McpServer/McpServer.test.ts``, and its title on wrapped services.

Each test's docstring is the Effect test title (with its ``describe``).
Effect wraps the service with object spread and ``Object.create``; the
Python counterparts are a ``copy.copy`` whose method is replaced, and an
object that forwards every other attribute to the server.
"""

from __future__ import annotations

import copy
import json
from typing import Any, cast

import pyfect as fx
from pyfect import layer, testing
from pyfect import schema as S
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_schema as MS
from pyfect.ai import mcp_server as M
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K
from pyfect.ai._mcp.core import ToolEntry, ToolSourceEntry
from pyfect.context import Context, Tag
from pyfect.errors import NoSuchElementException

from ._mcp import stdio_harness

PROTOCOL = P.v2025_11_25


def descriptor(name: str) -> MS.Tool:
    return {"name": name, "inputSchema": {"type": "object"}}


def text_result(text: str) -> MS.CallToolResult:
    return {"content": [{"type": "text", "text": text}]}


def listed_names(message: Any) -> list[str]:
    return [tool["name"] for tool in message["result"]["tools"]]


def call_text(message: Any) -> str:
    return message["result"]["content"][0]["text"]


def _stringify(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


@testing.effect
def test_applies_static_precedence_owns_routing_and_per_request_listing():
    """McpServer / toolSource / applies static precedence, owns routing, and per-request listing"""
    search = T.make("Search", success=S.String)
    static_visible = K.make(search)
    hidden_static = T.make("HiddenStatic", success=S.String)
    static_hidden = K.make(hidden_static)
    state: dict[str, Any] = {
        "names": ["Search", "HiddenStatic", "Deploy", "Status", "Deploy"],
        "during_list": fx.void,
    }
    failure_codes: list[float] = []
    observe = M.middleware(
        lambda effect, _: effect.tap_error(
            lambda error: fx.sync(lambda: failure_codes.append(error.code))
        )
    )

    # Methods of an instance check that registration keeps their receiver.
    class FirstSource:
        @property
        def list(self) -> fx.Effect[list[MS.Tool]]:
            return fx.suspend(
                lambda: state["during_list"].as_([descriptor(n) for n in state["names"]])
            )

        def owns(self, name: str) -> bool:
            return name != "Logs"

        def call(
            self, name: str, arguments: MS.JsonObject
        ) -> fx.Effect[MS.CallToolResult, NoSuchElementException]:
            if name == "Unknown":
                return fx.fail(NoSuchElementException())
            return fx.succeed(text_result(f"first:{name}:{_stringify(arguments)}"))

    first = FirstSource()
    registrations = layer.merge(
        M.toolkit(static_visible).pipe(
            layer.provide(
                static_visible.to_layer(search.handler(lambda _, __: fx.succeed("static")))
            )
        ),
        M.toolkit(static_hidden)
        .pipe(layer.provide(M.visibility(lambda _: fx.succeed(False)).layer))
        .pipe(
            layer.provide(
                static_hidden.to_layer(hidden_static.handler(lambda _, __: fx.succeed("hidden")))
            )
        ),
        layer.effect_discard(
            M.register_tool_source(list=first.list, call=first.call, owns=first.owns)
        ).pipe(layer.provide(observe.layer)),
        M.tool_source(
            list=fx.succeed([descriptor("Status"), descriptor("Logs")]),
            call=lambda name, arguments: fx.succeed(
                text_result(f"second:{name}:{_stringify(arguments)}")
            ),
        ),
    )
    harness = yield from stdio_harness(PROTOCOL, [PROTOCOL], layer=registrations)
    yield from harness.initialize()

    # Direct calls work without a prior list; static and hidden static never fall through.
    assert (
        call_text(
            (yield from harness.send_request("tools/call", {"name": "Search", "arguments": {}}))
        )
        == "static"
    )
    hidden = yield from harness.send_request(
        "tools/call", {"name": "HiddenStatic", "arguments": {}}
    )
    assert hidden["error"] == {"code": -32602, "message": "Tool 'HiddenStatic' not found"}
    status = yield from harness.send_request(
        "tools/call", {"name": "Status", "arguments": {"id": 1}}
    )
    assert call_text(status) == 'first:Status:{"id":1}'
    logs = yield from harness.send_request("tools/call", {"name": "Logs", "arguments": {"id": 2}})
    assert call_text(logs) == 'second:Logs:{"id":2}'
    # NoSuchElementException maps to an unknown tool without falling through to later
    # sources, and reaches middleware as an MCP error.
    unknown = yield from harness.send_request("tools/call", {"name": "Unknown", "arguments": {}})
    assert unknown["error"] == {"code": -32602, "message": "Tool 'Unknown' not found"}
    assert failure_codes == [-32602]

    assert listed_names((yield from harness.send_request("tools/list"))) == [
        "Search",
        "Deploy",
        "Status",
        "Logs",
    ]
    state["names"] = ["Deploy", "Extra"]
    assert listed_names((yield from harness.send_request("tools/list"))) == [
        "Search",
        "Deploy",
        "Extra",
        "Logs",
    ]
    # A tool registered during discovery does not shadow the source in that response.
    state["during_list"] = harness.server.add_tool(
        ToolEntry(descriptor("Extra"), Context.empty(), lambda _: fx.succeed(text_result("static")))
    )
    assert listed_names((yield from harness.send_request("tools/list"))) == [
        "Search",
        "Deploy",
        "Extra",
        "Logs",
    ]


class CurrentUser(Tag[str], key="test/ToolSource/CurrentUser"):
    pass


@testing.effect
def test_advertises_tools_capability_runs_middleware_and_allowlist_visibility_and_maps_errors():
    """McpServer / toolSource / advertises tools capability, runs middleware and allowlist visibility, and maps errors"""  # noqa: E501
    state: dict[str, Any] = {"user": "guest", "fail_list": False}
    auth = M.middleware(
        lambda effect, _: effect.pipe(fx.provide_service(CurrentUser, state["user"])),
        provides=CurrentUser,
    )
    allow_list = M.visibility(
        lambda options: CurrentUser().map(
            lambda user: user == "admin" or options.target == "Deploy"
        )
    )

    def listed(_: str) -> fx.Effect[list[MS.Tool], MS.InternalError]:
        if state["fail_list"]:
            return fx.fail(MS.InternalError("Upstream unavailable"))
        return fx.succeed([descriptor("Deploy"), descriptor("AdminReset")])

    @fx.fn
    def call(name: str, _: MS.JsonObject):
        if name == "Invalid":
            return (yield from fx.fail(MS.InvalidParams("Missing id")))
        if name == "Broken":
            return (yield from fx.fail(MS.InternalError("Upstream failed")))
        user = yield from CurrentUser()
        return text_result(f"{user}:{name}")

    registrations = M.tool_source(list=CurrentUser().flat_map(listed), call=call).pipe(
        layer.provide(allow_list.combine(auth).layer)
    )
    harness = yield from stdio_harness(PROTOCOL, [PROTOCOL], layer=registrations)
    initialized = yield from harness.initialize()
    assert initialized["result"]["capabilities"]["tools"] == {"listChanged": True}

    assert listed_names((yield from harness.send_request("tools/list"))) == ["Deploy"]
    admin_reset = yield from harness.send_request(
        "tools/call", {"name": "AdminReset", "arguments": {}}
    )
    assert admin_reset["error"] == {"code": -32602, "message": "Tool 'AdminReset' not found"}

    state["user"] = "admin"
    assert listed_names((yield from harness.send_request("tools/list"))) == ["Deploy", "AdminReset"]
    admin_reset = yield from harness.send_request(
        "tools/call", {"name": "AdminReset", "arguments": {}}
    )
    assert call_text(admin_reset) == "admin:AdminReset"
    invalid = yield from harness.send_request("tools/call", {"name": "Invalid", "arguments": {}})
    assert invalid["result"] == {
        "content": [{"type": "text", "text": "Missing id"}],
        "isError": True,
        "_meta": {"website.effect/toolError": {"kind": "invalidInput"}},
    }
    broken = yield from harness.send_request("tools/call", {"name": "Broken", "arguments": {}})
    assert broken["result"] == {
        "content": [{"type": "text", "text": "Upstream failed"}],
        "isError": True,
        "_meta": {"website.effect/toolError": {"kind": "internal"}},
    }

    state["fail_list"] = True
    error = (yield from harness.send_request("tools/list"))["error"]
    assert error["code"] == -32603
    assert error["message"] == "Upstream unavailable"


class _Forwarding:
    """``Object.create(server, {addToolSource: ...})``: its own
    ``add_tool_source``, the server's everything else."""

    def __init__(self, server: M.McpServerService, add_tool_source: Any) -> None:
        self._server = server
        self.add_tool_source = add_tool_source

    def __getattr__(self, name: str) -> Any:
        return getattr(self._server, name)


@testing.effect
def test_wrapped_services_share_server_state_and_intercept_tool_sources():
    """McpServer / wrapped services share server state and intercept tool sources"""
    server = yield from M.make()
    intercepted = 0

    def add_tool_source(entry: ToolSourceEntry) -> fx.Effect[None]:
        nonlocal intercepted
        intercepted += 1
        return server.add_tool_source(entry)

    registrations = layer.merge(
        M.middleware(lambda effect, _: effect, global_=True),
        M.tool_source(list=fx.succeed([]), call=lambda _, __: fx.die("unused")),
    )
    copied = copy.copy(server)
    copied.add_tool_source = add_tool_source
    for wrapped in (copied, cast("M.McpServerService", _Forwarding(server, add_tool_source))):
        yield from registrations.build().pipe(fx.provide_service(M.McpServer, wrapped))
    assert intercepted == 2
    # The global middleware went to the server both wrappers share.
    assert len(server.global_middleware) == 2
    assert server.has_registrations.tools
