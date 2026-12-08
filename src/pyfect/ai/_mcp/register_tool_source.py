"""Registering a tool source with the ``McpServer`` (Effect's
``McpServer.registerToolSource``): tools listed and called per request."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Never

import pyfect as fx
from pyfect._core import Effect
from pyfect._effect_args import require_effect
from pyfect.ai._mcp.core import McpServer, ToolSourceEntry
from pyfect.ai.mcp_schema import (
    CallToolResult,
    InputRequired,
    InternalError,
    InvalidParams,
    JsonObject,
    McpError,
    Tool,
)
from pyfect.effect import gen
from pyfect.errors import NoSuchElementException

type ToolSourceCall[RR] = Callable[
    [str, JsonObject],
    Effect[
        CallToolResult | InputRequired,
        InternalError | InvalidParams | NoSuchElementException,
        RR,
    ],
]
"""Calls a sourced tool by name with its arguments (``{}`` when the call
has none)."""


def register_tool_source[RR = Never](
    *,
    list: Effect[Sequence[Tool], McpError, RR],
    call: ToolSourceCall[RR],
    owns: Callable[[str], bool] | None = None,
) -> Effect[None, Never, McpServer | RR]:
    """Register tools that each request lists and calls for itself.

    ``list`` runs on every ``tools/list`` (nothing is cached); its failure
    fails the request with its JSON-RPC error, and a name it returns twice
    is listed once. ``call`` serves the names ``owns`` accepts (every name
    when ``owns`` is ``None``) that no tool is registered under, hidden or
    not; it fails with ``NoSuchElementException`` for a tool it does not
    know, which the client gets as an unknown tool and middleware as an
    error with code -32602. A name belongs to the first source that owns
    it, so a listed tool is listed by that source only, and a call goes to
    it without a list before.

    Middleware but the visibility checks runs once around ``list``, with
    ``target`` ``""`` and no ``payload``; each visibility check, and the
    middleware outside it, then runs for each tool listed. The server has
    no input schema to check a call against, so ``call`` checks its own
    arguments (and 2026-07-28's parameter headers are not compared).
    ``RR``, the services ``list`` and ``call`` read, are per request: MCP
    middleware provides them."""
    require_effect(list, "list")

    @gen
    def register():
        server = yield from McpServer()
        services = yield from fx.context()
        yield from server.add_tool_source(ToolSourceEntry(list, call, owns, services))

    return register
