"""pyfect's MCP tool sources beyond Effect's tests: an ``owns`` that raises
fails only the request that asked it, and a copy of the service counts list
changes with the server it copies."""

from __future__ import annotations

import copy
from typing import Any

from oracle._mcp import stdio_harness

import pyfect as fx
from pyfect import testing
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_server as M

PROTOCOL = P.v2025_11_25


def _owns(name: str) -> bool:
    if name == "Raises":
        raise RuntimeError("owns failed")
    return True


@testing.effect
def test_an_owns_that_raises_fails_only_its_request():
    source = M.register_tool_source(
        list=fx.succeed([]),
        call=lambda name, _: fx.succeed({"content": [{"type": "text", "text": name}]}),
        owns=_owns,
    )
    harness = yield from stdio_harness(PROTOCOL, [PROTOCOL], source)
    yield from harness.initialize()

    raised: Any = yield from harness.send_request("tools/call", {"name": "Raises", "arguments": {}})
    assert raised["error"]["code"] == -32603
    served: Any = yield from harness.send_request("tools/call", {"name": "Echo", "arguments": {}})
    assert served["result"]["content"] == [{"type": "text", "text": "Echo"}]


@testing.effect
def test_a_copied_service_counts_list_changes_with_its_server():
    server = yield from M.make()
    copied = copy.copy(server)
    yield from copied.add_tool_source(
        M.ToolSourceEntry(fx.succeed([]), lambda _, __: fx.die("unused"))
    )
    yield from fx.yield_now()
    assert server.list_change_revision == copied.list_change_revision == 1
