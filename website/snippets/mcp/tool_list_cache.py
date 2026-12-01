from collections.abc import Callable
from dataclasses import dataclass

import pyfect as fx
from pyfect import duration
from pyfect.ai.mcp_client import McpClientService
from pyfect.ai.mcp_client_error import McpClientError
from pyfect.ai.mcp_schema import Tool


@dataclass(frozen=True, slots=True)
class ToolsKey:
    # Your app's id for one server and the settings its clients connect with.
    server: str
    # Your app's id for one access token, new when the token changes. Never the token itself.
    authorization: str


@dataclass(frozen=True, slots=True)
class LoadedTools:
    tools: tuple[Tool, ...]
    fresh_for: duration.Duration


def fresh_for(exit: fx.Exit[LoadedTools, McpClientError], _key: ToolsKey) -> duration.Duration:
    return exit.value.fresh_for if isinstance(exit, fx.Success) else duration.zero


def make_tools_cache(client_for: Callable[[ToolsKey], McpClientService]):
    """`client_for` must return the client connected with the key's own access token."""

    @fx.fn
    def load(key: ToolsKey):
        # Not from the McpClient service: that would be the caller's client, not the key's.
        took, listed = yield from client_for(key).list_tools_with_cache_hint().timed()
        hint = listed.cache_hint
        # Count the TTL from before the request. Zero keeps nothing.
        left = duration.zero if hint is None else duration.millis(hint.ttl_ms) - took
        return LoadedTools(tuple(listed.tools), max(left, duration.zero))

    # Every list has its own authorization's key, "public" or not, so none is shared.
    return fx.Cache.make(load, capacity=100, time_to_live=fresh_for)
