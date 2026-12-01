"""A head or chunk line sent a byte at a time costs the live server linear time.

Every arrival used to search the whole buffered head again (for its end and for a bare LF),
so a client dripping a 16 KiB head one byte per packet cost the event loop about a second of
CPU, and a few such connections could stall every other request. llhttp parses
incrementally; each byte is now searched once.
"""

import re
from collections.abc import Callable
from typing import Any

import pytest
from _guards import guards

import pyfect as fx
from pyfect.effect import Effect, succeed
from pyfect.http.live_server import _inbound as _inbound_module
from pyfect.http.live_server._inbound import BareLineFeed, Inbound


class _Drip:
    """A connection that receives ``data`` one byte per read."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.sent = 0

    def pull_into(self, take: Callable[[tuple[bytes, ...]], bool]) -> Effect[bool]:
        if self.sent == len(self.data):
            return succeed(False)
        byte = self.data[self.sent : self.sent + 1]
        self.sent += 1
        return succeed(take((byte,)))


def _inbound(data: bytes) -> Inbound:
    return Inbound(_Drip(data))  # pyright: ignore[reportArgumentType]


class _Searched(bytearray):
    """Pending bytes that count how many of them ``find`` was asked to search."""

    searched = 0

    def find(self, sub: Any, start: Any = 0, end: Any = None, /) -> int:
        self.searched += (len(self) if end is None else end) - start
        return super().find(sub, start, end)


class _CountedPattern:
    """``_BARE_LF``, counting the bytes it was asked to search."""

    def __init__(self, pattern: re.Pattern[bytes]) -> None:
        self.pattern = pattern
        self.searched = 0

    def search(self, data: bytearray, start: int, end: int) -> re.Match[bytes] | None:
        self.searched += end - start
        return self.pattern.search(data, start, end)


@guards("5c8d2280", "live-server-head-rescanned")
def test_a_dripped_head_is_searched_once(monkeypatch: pytest.MonkeyPatch):
    # Counted, not timed: against the bug a timed run took the hang alarm's whole minute and
    # passed when it ended just before it.
    bare = _CountedPattern(_inbound_module._BARE_LF)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(_inbound_module, "_BARE_LF", bare)
    head = b"GET / HTTP/1.1\r\nhost: a\r\nx: " + b"a" * 2048
    inbound = _inbound(head + b"\r\n\r\n")
    pending = _Searched()
    inbound._pending = pending  # pyright: ignore[reportPrivateUsage]
    assert fx.run_sync(inbound.read_head(10**7).or_die()) == head
    assert bare.searched >= len(head)
    # Each byte once, and the three before it that may begin the blank line.
    assert len(head) <= pending.searched <= 4 * (len(head) + 4)
    assert bare.searched <= 2 * (len(head) + 4)


def test_dripped_heads_and_lines_parse_as_whole_ones():
    inbound = _inbound(b"\r\n\nGET / HTTP/1.1\r\nhost: a\r\n\r\n5\r\nrest")
    assert fx.run_sync(inbound.read_head(1024).or_die()) == b"GET / HTTP/1.1\r\nhost: a"
    assert fx.run_sync(inbound.read_line(1024, succeed).or_die()) == b"5"
    bare = _inbound(b"GET / HTTP/1.1\r\nhost: a\nx: b\r\n\r\n")
    assert isinstance(fx.run_sync(bare.read_head(1024).flip().or_die()), BareLineFeed)
    lf_only = _inbound(b"5\n")
    assert fx.run_sync(lf_only.read_line(1024, succeed).or_die()) is None
