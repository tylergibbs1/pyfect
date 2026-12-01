"""The MCP guide's tool list cache (``website/snippets/mcp/tool_list_cache.py``): who it
shares a list with, how long it keeps one, and what it never keeps. Each client is a real one,
of an in-process server with made-up replies, and the time is the test clock's."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from oracle.test_mcp_client_cache_hint import Listing, listing, names, page

import pyfect as fx
from pyfect import testing
from pyfect.ai import mcp_protocol
from pyfect.ai.mcp_client import McpClientService, ToolsWithCacheHint
from pyfect.ai.mcp_client_error import McpClientError

SNIPPET = Path(__file__).parent.parent / "website" / "snippets" / "mcp" / "tool_list_cache.py"


def _load_example() -> Any:
    spec = importlib.util.spec_from_file_location("tool_list_cache", SNIPPET)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


example = _load_example()
ALICE = example.ToolsKey("docs", "alice-1")
BOB = example.ToolsKey("docs", "bob-1")
ALICE_ELSEWHERE = example.ToolsKey("search", "alice-1")


def cache_of(clients: dict[Any, Listing]) -> fx.Effect[fx.Cache[Any, Any, McpClientError]]:
    def client_for(key: Any) -> McpClientService:
        return clients[key].client

    return example.make_tools_cache(client_for)


@pytest.mark.parametrize("scope", ["private", "public"])
@testing.effect
def test_a_list_is_kept_for_one_authorization_on_one_server(scope: str):
    clients: dict[Any, Listing] = {}
    for key, tool in ((ALICE, "alice"), (BOB, "bob"), (ALICE_ELSEWHERE, "elsewhere")):
        clients[key] = yield from listing(
            lambda _, tool=tool: fx.succeed(page(tool, 60_000, scope))
        )
    cache = yield from cache_of(clients)
    for _ in range(2):
        for key, tool in ((ALICE, "alice"), (BOB, "bob"), (ALICE_ELSEWHERE, "elsewhere")):
            assert names((yield from cache.get(key)).tools) == [tool]
    assert [len(clients[key].requests) for key in clients] == [1, 1, 1]


@testing.effect
def test_a_list_expires_exactly_at_its_ttl():
    alice = yield from listing(lambda _: fx.succeed(page("t", 1000, "private")))
    cache = yield from cache_of({ALICE: alice})
    yield from cache.get(ALICE)
    yield from testing.adjust("999 millis")
    yield from cache.get(ALICE)
    assert len(alice.requests) == 1
    yield from testing.adjust("1 millis")
    yield from cache.get(ALICE)
    assert len(alice.requests) == 2


@testing.effect
def test_the_ttl_counts_from_before_the_first_page_is_requested():
    """Two pages of 300 ms each leave 400 ms of the first page's 1000 ms."""

    def answer(cursor: str) -> fx.Effect[dict[str, Any]]:
        found = page("a", 1000, "private", "1") if cursor == "" else page("b", 5000, "private")
        return fx.sleep("300 millis").as_(found)

    alice = yield from listing(answer)
    cache = yield from cache_of({ALICE: alice})
    loading = yield from cache.get(ALICE).fork()
    yield from testing.adjust("600 millis")
    assert names((yield from loading.join()).tools) == ["a", "b"]
    yield from testing.adjust("399 millis")
    yield from cache.get(ALICE)
    assert len(alice.requests) == 2
    yield from testing.adjust("1 millis")
    again = yield from cache.get(ALICE).fork()
    yield from testing.adjust("600 millis")
    yield from again.join()
    assert len(alice.requests) == 4


@pytest.mark.parametrize("ttl", [0, 100, 300])
@testing.effect
def test_a_list_with_no_time_left_is_not_kept(ttl: int):
    """A TTL of 0, and one that ended before or just as the list arrived."""
    alice = yield from listing(lambda _: fx.sleep("300 millis").as_(page("t", ttl, "private")))
    cache = yield from cache_of({ALICE: alice})
    for asked in (1, 2):
        loading = yield from cache.get(ALICE).fork()
        yield from testing.adjust("300 millis")
        yield from loading.join()
        assert len(alice.requests) == asked
        assert (yield from cache.size()) == 0


@testing.effect
def test_a_ttl_of_zero_is_not_kept_when_no_time_passes():
    alice = yield from listing(lambda _: fx.succeed(page("t", 0, "private")))
    cache = yield from cache_of({ALICE: alice})
    for asked in (1, 2):
        yield from cache.get(ALICE)
        assert len(alice.requests) == asked
        assert (yield from cache.size()) == 0


@testing.effect
def test_a_list_without_a_hint_is_not_kept():
    alice = yield from listing(
        lambda _: fx.succeed(page("t", 60_000, "public")), protocol=mcp_protocol.v2025_11_25
    )
    listed: ToolsWithCacheHint = yield from alice.client.list_tools_with_cache_hint()
    assert listed.cache_hint is None
    cache = yield from cache_of({ALICE: alice})
    for asked in (2, 3):
        assert names((yield from cache.get(ALICE)).tools) == ["t"]
        assert len(alice.requests) == asked
        assert (yield from cache.size()) == 0


@testing.effect
def test_a_failed_request_keeps_nothing():
    replies = [{"resultType": "complete", "tools": "invalid"}, page("t", 60_000, "private")]
    alice = yield from listing(lambda _: fx.sync(lambda: replies.pop(0)))
    cache = yield from cache_of({ALICE: alice})
    assert isinstance((yield from cache.get(ALICE).exit()), fx.Failure)
    assert (yield from cache.size()) == 0
    assert names((yield from cache.get(ALICE)).tools) == ["t"]


@testing.effect
def test_an_interrupted_request_keeps_nothing():
    asked = fx.Deferred[None]()
    replies = [asked.succeed(None).and_then(fx.never), fx.succeed(page("t", 60_000, "private"))]
    alice = yield from listing(lambda _: replies.pop(0))
    cache = yield from cache_of({ALICE: alice})
    loading = yield from cache.get(ALICE).fork()
    yield from asked.wait()
    yield from loading.interrupt()
    assert (yield from cache.size()) == 0
    assert names((yield from cache.get(ALICE)).tools) == ["t"]


@testing.effect
def test_callers_at_once_share_one_request_so_none_stores_an_older_list():
    alice = yield from listing(lambda _: fx.sleep("100 millis").as_(page("t", 60_000, "private")))
    cache = yield from cache_of({ALICE: alice})
    first = yield from cache.get(ALICE).fork()
    second = yield from cache.get(ALICE).fork()
    yield from testing.adjust("100 millis")
    assert (yield from first.join()) is (yield from second.join())
    assert len(alice.requests) == 1


@testing.effect
def test_the_cache_keeps_at_most_100_lists():
    alice = yield from listing(lambda _: fx.succeed(page("t", 60_000, "private")))
    keys = [example.ToolsKey("docs", f"user-{number}") for number in range(101)]
    cache = yield from cache_of(dict.fromkeys(keys, alice))
    for key in keys:
        yield from cache.get(key)
    assert (yield from cache.size()) == 100
