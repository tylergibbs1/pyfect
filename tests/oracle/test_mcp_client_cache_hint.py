"""Edges of ``McpClientService.list_tools_with_cache_hint`` that Effect's own tests leave open:
which page's hint wins, invalid hints, the bounds it shares with ``list_tools``, and that the
hints belong to one run. Effect's titles are in ``test_mcp_client.py``."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any, Literal

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.ai import mcp_client as C
from pyfect.ai import mcp_client_error as CE
from pyfect.ai import mcp_protocol as P
from pyfect.ai.mcp_client_error import McpClientError
from pyfect.ai.mcp_schema import Tool
from pyfect.deferred import Deferred
from pyfect.exit import Failure
from pyfect.http.client import HttpClient
from pyfect.http.client import make as make_http_client
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse
from pyfect.http.response import make as make_response

from ._ai_http import body_json
from ._mcp import MCP_ENDPOINT
from .test_mcp_client import DISCOVER_RESULT, SLOW_TOOL, json_result, scripted_reply

type Scope = Literal["public", "private"]
type Answer = Callable[[str], fx.Effect[dict[str, Any]]]
"""The ``tools/list`` result for a cursor (``""`` on the first page)."""


@dataclasses.dataclass
class Listing:
    client: C.McpClientService
    requests: list[dict[str, Any]]
    """Each ``tools/list`` request's message, without its id."""


def listing(
    answer: Answer,
    *,
    protocol: C.ClientProtocol = P.v2026_07_28,
    capabilities: dict[str, Any] | None = None,
) -> fx.Effect[Listing, McpClientError, Any]:
    requests: list[dict[str, Any]] = []

    def handle(request: HttpClientRequest) -> fx.Effect[HttpClientResponse]:
        if request.method == "DELETE":  # the end of an older protocol's session
            return fx.succeed(make_response(request, None, status=202))
        message: dict[str, Any] = body_json(request)
        if message["method"] == "server/discover" and capabilities is not None:
            found = {**DISCOVER_RESULT, "capabilities": capabilities}
            return fx.succeed(json_result(request, message, found))
        if message["method"] == "tools/list":
            requests.append({key: value for key, value in message.items() if key != "id"})
            cursor: str = message["params"].get("cursor", "")
            return answer(cursor).map(lambda result: json_result(request, message, result))
        if "id" not in message:
            return fx.succeed(make_response(request, None, status=202))
        return fx.succeed(scripted_reply(protocol, message, request))

    http = make_http_client(lambda request, _url, _signal, _fiber: handle(request))

    @fx.gen
    def run():
        transport = yield from C.http(url=MCP_ENDPOINT, protocol=protocol).pipe(
            fx.provide_service(HttpClient, http)
        )
        client = yield from C.make(name="test-client", version="1.0.0").pipe(
            fx.provide_service(C.Transport, transport)
        )
        return Listing(client, requests)

    return run


def page(
    name: str | None, ttl: object, scope: object, next_cursor: str | None = None
) -> dict[str, Any]:
    more = {} if next_cursor is None else {"nextCursor": next_cursor}
    tools = [] if name is None else [{**SLOW_TOOL, "name": name}]
    cache = {"ttlMs": ttl, "cacheScope": scope}
    return {"resultType": "complete", "tools": tools, **cache, **more}


def pages(*hints: tuple[int, Scope]) -> Answer:
    def answer(cursor: str) -> fx.Effect[dict[str, Any]]:
        index = int(cursor or "0")
        more = str(index + 1) if index + 1 < len(hints) else None
        return fx.succeed(page(f"t{index}", *hints[index], more))

    return answer


def names(tools: list[Tool]) -> list[str]:
    return [tool["name"] for tool in tools]


@pytest.mark.parametrize(
    ("hints", "expected"),
    [
        pytest.param([(5, "public")], (5, "public"), id="one-public"),
        pytest.param([(5, "private")], (5, "private"), id="one-private"),
        pytest.param([(0, "public")], (0, "public"), id="one-zero"),
        pytest.param([(1, "public"), (2, "public"), (3, "public")], (1, "public"), id="low-first"),
        pytest.param([(2, "public"), (1, "public"), (3, "public")], (1, "public"), id="low-middle"),
        pytest.param([(3, "public"), (2, "public"), (1, "public")], (1, "public"), id="low-last"),
        pytest.param([(3, "public"), (0, "public"), (1, "public")], (0, "public"), id="zero"),
        pytest.param([(0, "public"), (3, "public")], (0, "public"), id="zero-first"),
        pytest.param(
            [(3, "private"), (1, "public"), (2, "public")], (1, "private"), id="private-first"
        ),
        pytest.param(
            [(1, "public"), (3, "private"), (2, "public")], (1, "private"), id="private-middle"
        ),
        pytest.param(
            [(1, "public"), (2, "public"), (3, "private")], (1, "private"), id="private-last"
        ),
    ],
)
@testing.effect
def test_the_lowest_ttl_and_public_only_if_every_page_is(
    hints: list[tuple[int, Scope]], expected: tuple[int, Scope]
):
    found = yield from listing(pages(*hints))
    result = yield from found.client.list_tools_with_cache_hint()
    assert names(result.tools) == [f"t{index}" for index in range(len(hints))]
    assert result.cache_hint == C.ListCacheHint(*expected)


@testing.effect
def test_an_empty_list_has_its_hint():
    found = yield from listing(lambda _: fx.succeed(page(None, 7, "public")))
    result = yield from found.client.list_tools_with_cache_hint()
    assert result == C.ToolsWithCacheHint([], C.ListCacheHint(7, "public"))


@testing.effect
def test_a_page_whose_tools_the_transport_cannot_call_still_counts():
    """Tools are left out as in ``list_tools``, after every page's hint was read."""
    region = {"type": "string", "x-mcp-header": "Region"}
    schema = {"type": "object", "properties": {"r": {"type": "array", "items": region}}}
    uncallable = {**page(None, 1, "private"), "tools": [{"name": "x", "inputSchema": schema}]}

    def answer(cursor: str) -> fx.Effect[dict[str, Any]]:
        return fx.succeed(page("t", 9, "public", "1") if cursor == "" else uncallable)

    found = yield from listing(answer)
    result = yield from found.client.list_tools_with_cache_hint()
    assert (names(result.tools), result.cache_hint) == (["t"], C.ListCacheHint(1, "private"))
    assert names((yield from found.client.list_tools())) == ["t"]


_MISSING = object()


@pytest.mark.parametrize("bad_page", [0, 1])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        *(("ttlMs", value) for value in (_MISSING, None, -1, 1.5, True, "5", 2**53)),
        *(("cacheScope", value) for value in (_MISSING, None, "shared", 1)),
    ],
)
@testing.effect
def test_an_invalid_hint_fails_either_scan_alike(bad_page: int, field: str, value: object):
    def answer(cursor: str) -> fx.Effect[dict[str, Any]]:
        index = int(cursor or "0")
        result = page(f"t{index}", 5, "public", "1" if index == 0 else None)
        if index == bad_page:
            del result[field]
            if value is not _MISSING:
                result[field] = value
        return fx.succeed(result)

    found = yield from listing(answer)
    hinted = yield from found.client.list_tools_with_cache_hint().flip()
    listed = yield from found.client.list_tools().flip()
    assert isinstance(hinted.reason, CE.ValidationError)
    assert isinstance(listed.reason, CE.ValidationError)
    assert hinted.reason.description == listed.reason.description
    assert len(found.requests) == 2 * (bad_page + 1)


@testing.effect
def test_an_older_protocol_ignores_hint_fields():
    found = yield from listing(pages((5, "public")), protocol=P.v2025_11_25)
    result = yield from found.client.list_tools_with_cache_hint()
    assert (names(result.tools), result.cache_hint) == (["t0"], None)


@testing.effect
def test_limits_are_checked_before_the_capability():
    found = yield from listing(pages((5, "public")), capabilities={})
    scan = found.client.list_tools_with_cache_hint
    error = yield from scan(limits={"max_pages": -1}).flip()
    assert isinstance(error.reason, CE.ConfigurationError)
    assert (yield from scan()) == C.ToolsWithCacheHint([], None)
    assert found.requests == []


@testing.effect
def test_both_scans_send_the_same_requests():
    found = yield from listing(pages((3, "public"), (2, "public"), (1, "public")))
    tools = yield from found.client.list_tools()
    listed = list(found.requests)
    found.requests.clear()
    assert (yield from found.client.list_tools_with_cache_hint()).tools == tools
    assert found.requests == listed
    assert [request["params"].get("cursor") for request in listed] == [None, "1", "2"]


@pytest.mark.parametrize(
    ("limits", "description"),
    [
        ({"max_pages": 1}, "MCP tools discovery exceeded its page limit"),
        ({"max_pages": 0}, "MCP tools discovery exceeded its page limit"),
        ({"max_items": 1}, "MCP tools discovery exceeded its item limit"),
    ],
)
@testing.effect
def test_the_scan_has_the_page_and_item_limits(limits: C.DiscoveryLimitsOptions, description: str):
    found = yield from listing(pages((5, "public"), (5, "public")))
    error = yield from found.client.list_tools_with_cache_hint(limits=limits).flip()
    assert isinstance(error.reason, CE.LimitError)
    assert error.reason.description == description


@testing.effect
def test_a_repeated_cursor_fails_the_scan():
    found = yield from listing(lambda _: fx.succeed(page("t", 5, "public", "again")))
    error = yield from found.client.list_tools_with_cache_hint().flip()
    assert isinstance(error.reason, CE.LimitError)
    assert error.reason.description == "MCP tools discovery repeated a cursor"
    assert len(found.requests) == 2


@pytest.mark.parametrize("timeout", [None, "1 second"])
@testing.effect
def test_the_scan_has_the_discovery_deadline(timeout: str | None):
    found = yield from listing(lambda _: fx.never)
    scan = yield from (found.client.list_tools_with_cache_hint(timeout=timeout).flip().fork())
    yield from testing.adjust("999 millis" if timeout else "59999 millis")
    assert scan.poll_unsafe() is None
    yield from testing.adjust("1 millis")
    error = yield from scan.join()
    assert isinstance(error.reason, CE.TimeoutError)
    assert error.reason.operation == "tools discovery"


# --- one run's hints ---------------------------------------------------------------------


@testing.effect
def test_running_the_effect_again_starts_with_no_hint():
    hints: list[tuple[int, Scope]] = [(1, "private"), (9, "public")]

    def answer(_: str) -> fx.Effect[dict[str, Any]]:
        return fx.sync(lambda: page("t", *hints.pop(0)))

    found = yield from listing(answer)
    scan = found.client.list_tools_with_cache_hint()
    assert (yield from scan).cache_hint == C.ListCacheHint(1, "private")
    assert (yield from scan).cache_hint == C.ListCacheHint(9, "public")


@dataclasses.dataclass
class Gated:
    """The first run's second page waits for ``release``; a cursor names its run."""

    release: Deferred[dict[str, Any]]
    waiting: Deferred[None]
    runs: int = 0

    def answer(self, cursor: str) -> fx.Effect[dict[str, Any]]:
        if cursor == "first":
            return self.waiting.succeed(None).and_then(self.release.wait())
        if cursor == "second":
            return fx.succeed(page("b1", 8, "public"))
        return fx.sync(self._first_page)

    def _first_page(self) -> dict[str, Any]:
        self.runs += 1
        if self.runs == 1:
            return page("a0", 1, "private", "first")
        return page("b0", 9, "public", "second")


@fx.gen
def gated():
    release = yield from Deferred[dict[str, Any]].make()
    waiting = yield from Deferred[None].make()
    return Gated(release, waiting)


@testing.effect
def test_two_runs_at_once_keep_their_own_hints():
    server = yield from gated
    found = yield from listing(server.answer)
    scan = found.client.list_tools_with_cache_hint()
    first = yield from scan.fork()
    yield from server.waiting.wait()
    second = yield from scan
    assert (names(second.tools), second.cache_hint) == (["b0", "b1"], C.ListCacheHint(8, "public"))
    yield from server.release.succeed(page("a1", 4, "public"))
    result = yield from first.join()
    assert (names(result.tools), result.cache_hint) == (["a0", "a1"], C.ListCacheHint(1, "private"))


@pytest.mark.parametrize("ending", ["interrupt", "invalid"])
@testing.effect
def test_a_scan_that_ends_between_pages_leaves_nothing_behind(ending: str):
    server = yield from gated
    found = yield from listing(server.answer)
    scan = found.client.list_tools_with_cache_hint()
    first = yield from scan.fork()
    yield from server.waiting.wait()
    if ending == "interrupt":
        yield from first.interrupt()
    else:
        yield from server.release.succeed(page("a1", -1, "public"))
    exit = yield from first.await_exit()
    assert isinstance(exit, Failure)
    assert exit.cause.has_interrupts == (ending == "interrupt")
    again = yield from scan
    assert (names(again.tools), again.cache_hint) == (["b0", "b1"], C.ListCacheHint(8, "public"))


# --- subclasses --------------------------------------------------------------------------


class _OwnList(C.McpClientService):
    __slots__ = ()

    def list_tools(
        self, *, timeout: Any = None, limits: C.DiscoveryLimitsOptions | None = None
    ) -> fx.Effect[list[Tool], McpClientError]:
        return fx.succeed([])


class _OwnHint(C.McpClientService):
    __slots__ = ()

    def list_tools_with_cache_hint(
        self, *, timeout: Any = None, limits: C.DiscoveryLimitsOptions | None = None
    ) -> fx.Effect[C.ToolsWithCacheHint, McpClientError]:
        return fx.succeed(C.ToolsWithCacheHint([], None))


def _as[T: C.McpClientService](cls: type[T], client: C.McpClientService) -> T:
    return cls(*(getattr(client, field.name) for field in dataclasses.fields(client)))


@testing.effect
def test_neither_method_calls_the_other_one_a_subclass_overrides():
    found = yield from listing(pages((5, "public")))
    own_list = _as(_OwnList, found.client)
    assert (yield from own_list.list_tools()) == []
    result = yield from own_list.list_tools_with_cache_hint()
    assert (names(result.tools), result.cache_hint) == (["t0"], C.ListCacheHint(5, "public"))
    own_hint = _as(_OwnHint, found.client)
    assert (yield from own_hint.list_tools_with_cache_hint()).tools == []
    assert names((yield from own_hint.list_tools())) == ["t0"]
