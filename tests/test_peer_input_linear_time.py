"""(pyfect) Parsing what a peer sends takes time linear in its length.

Each case is input a client controls (a request path, a header, an MCP resource
URI) given to the parser that reads it, at two sizes eight times apart. A new
parser of peer input belongs in this table."""

from __future__ import annotations

from collections.abc import Callable
from typing import Self, SupportsIndex, TypedDict, override

import pytest
from _growth import GUARD_FACTOR, assert_near_linear
from _guards import guards

from pyfect import schema as S
from pyfect.http import cookies
from pyfect.http.find_my_way._router import (
    Router,
    _safe_decode_uri,  # pyright: ignore[reportPrivateUsage]
)
from pyfect.http.web import WebRequest
from pyfect.http_api._path import to_router_path

type Case = Callable[[int], Callable[[], object]]


def _percent_25_path(n: int) -> Callable[[], object]:
    path = "/" + "%25" * n
    return lambda: _safe_decode_uri(path)


class _Three(TypedDict):
    a: str
    b: str
    c: str


def _comma_params(n: int) -> Callable[[], object]:
    """An HttpApi path whose parameters are joined by a character find-my-way
    does not split on, and a segment of them ending where no split matches."""
    params = S.Struct(_Three)
    router = Router[str]()
    router.on("GET", to_router_path("/geo/:a,:b,:c", params), "geo")
    path = "/geo/" + "," * n + "%0A"
    return lambda: router.find("GET", path)


def _repeated_header(n: int) -> Callable[[], object]:
    """An ASGI request's head: some servers (httptools) set no head limit."""
    request = WebRequest("http://localhost/", headers=[("x", "a")] * n)
    return lambda: request.headers


CASES: dict[str, tuple[Case, int]] = {
    "ASGI request with many lines of one header": (_repeated_header, 20_000),
    "find-my-way path with %25 runs": (_percent_25_path, 20_000),
    "HttpApi parameters joined by a comma": (_comma_params, 100),
}
"""Each case and an input size (the cost of a quadratic case at 8x should
stay at seconds, so it fails quickly)."""


_GUARDS = {
    "ASGI request with many lines of one header": guards(
        "ce40a38a", "header-lines-joined-per-line"
    ),
    "find-my-way path with %25 runs": guards("b81c53e9", "router-escapes-spliced"),
    "HttpApi parameters joined by a comma": guards(
        "3db5d666", "http-api-parameter-crosses-separator"
    ),
}


@pytest.mark.parametrize(
    "name", [pytest.param(name, marks=[_GUARDS[name]]) for name in sorted(CASES)]
)
def test_peer_input_is_parsed_in_linear_time(name: str) -> None:
    make, size = CASES[name]
    # Exponent 4/3 over GUARD_FACTOR, up to the same largest size as over 8 before.
    assert_near_linear(
        make, size // 2, 8 * size, factor=GUARD_FACTOR, bound=GUARD_FACTOR ** (4 / 3)
    )


class _Counted(str):
    """Text that adds to ``read`` each character its searches look at and its slices (counted
    too) copy."""

    __slots__ = ("read",)
    read: list[int]

    def __new__(cls, text: str, read: list[int]) -> Self:
        self = super().__new__(cls, text)
        self.read = read
        return self

    @override
    def find(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None, /
    ) -> int:
        first, last, _ = slice(start, end).indices(len(self))
        found = super().find(sub, start, end)
        self.read.append(max(last - first, 0) if found == -1 else found + len(sub) - first)
        return found

    @override
    def rfind(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None, /
    ) -> int:
        first, last, _ = slice(start, end).indices(len(self))
        found = super().rfind(sub, start, end)
        self.read.append(max(last - first, 0) if found == -1 else last - found)
        return found

    @override
    def index(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None, /
    ) -> int:
        if (found := self.find(sub, start, end)) == -1:
            raise ValueError("substring not found")
        return found

    @override
    def rindex(
        self, sub: str, start: SupportsIndex | None = None, end: SupportsIndex | None = None, /
    ) -> int:
        if (found := self.rfind(sub, start, end)) == -1:
            raise ValueError("substring not found")
        return found

    @override
    def __getitem__(self, key: SupportsIndex | slice) -> _Counted:
        part = _Counted(super().__getitem__(key), self.read)
        self.read.append(len(part))
        return part


def _assert_skips_segments_at_once(parse: Callable[[str], object]) -> None:
    """``parse`` reads a Cookie header of 1,000 segments without ``=`` about once. Counted, not
    timed: a time also holds each segment's fixed cost, which rescans may not stand out from."""
    n = 1_000
    read: list[int] = []
    header = _Counted(";" * n + "=x", read)
    assert parse(header) == {"": "x"}
    # The ``=`` comes after all n semicolons, so the search for it reads each of them.
    assert sum(read) >= n, f"the counter saw {sum(read)} characters read, under {n}"
    # A pass for each search: the next ``;``, the next ``=`` and back to the ``;`` before it.
    # One pass finds this ``=``; the others stop at once, leaving room for the one-letter pair.
    # A rescan of the rest for each segment reads n / 2 passes.
    limit = 3 * len(header)
    assert sum(read) <= limit, f"{sum(read)} characters read, over {limit}"


@guards("0be98c4b", "cookie-segments-rescanned")
def test_cookie_segments_without_equals_are_read_about_once() -> None:
    _assert_skips_segments_at_once(cookies.parse_header)


def test_a_cookie_parser_the_counter_cannot_see_fails() -> None:
    with pytest.raises(AssertionError, match="the counter saw 0 characters read"):
        _assert_skips_segments_at_once(lambda header: cookies.parse_header(str(header)))


def test_comma_joined_parameters_still_match() -> None:
    params = S.Struct(_Three)
    router = Router[str]()
    router.on("GET", to_router_path("/geo/:a,:b,:c", params), "geo")
    found = router.find("GET", "/geo/1,2,3,4")
    assert found is not None
    assert dict(found.params) == {"a": "1", "b": "2", "c": "3,4"}


def test_cookie_segments_without_equals_are_skipped() -> None:
    assert cookies.parse_header("a;b;c=1; d ;e=2") == {"c": "1", "e": "2"}
    assert cookies.parse_header(";;;=x") == {"": "x"}


def test_percent_25_is_kept_encoded_for_parameters() -> None:
    assert _safe_decode_uri("/a%25b%41?q") == ("/a%25bA", "q", True)
    assert _safe_decode_uri("/%25%25") == ("/%25%25", "", True)
