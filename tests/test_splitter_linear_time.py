"""(pyfect) Every line and frame splitter takes time linear in its input, however it is chunked.

A splitter that searched its whole pending buffer again for each arriving chunk, or copied
the buffer to add a chunk to it, cost quadratic time when a peer trickled one long line in
small chunks (Effect's RPC NDJSON parser does this too): a 16 MiB line sent 16 bytes at a time
took minutes of CPU. Here each splitter is fed a long line in small chunks, and many short
lines in one chunk, at two sizes four times apart. Linear work grows four times; the check
allows eight, where quadratic work grows sixteen.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from _copies import Copies
from _growth import GUARD_FACTOR, assert_near_linear
from _guards import guards

from pyfect import schema as S
from pyfect.channel._text import (
    _LineSplitter,  # pyright: ignore[reportPrivateUsage]
)
from pyfect.encoding import schema_binary, sse
from pyfect.encoding.csv._parser import Parser as CsvParser
from pyfect.encoding.ndjson import _ByteLines  # pyright: ignore[reportPrivateUsage]
from pyfect.http.multipart_parser._headers import HeadersParser
from pyfect.rpc.serialization import make_ndjson
from pyfect.sql.clickhouse._rows import RowSplitter

_SIZE = 256 * 1024
_CHUNK = 16

type Run = Callable[[int], Callable[[], None]]
"""Given a size, the work of splitting that much input."""


def _pieces[T: (str, bytes)](data: T, size: int = _CHUNK) -> list[T]:
    return [data[i : i + size] for i in range(0, len(data), size)]


def _rpc_ndjson(line: str | bytes) -> Callable[[], None]:
    chunks = _pieces(line + "\n") if isinstance(line, str) else _pieces(line + b"\n")

    def work() -> None:
        parser = make_ndjson(max_buffer_size="unbounded").make_unsafe()
        for chunk in chunks:
            parser.decode(chunk)

    return work


def _rows(line: bytes) -> Callable[[], None]:
    chunks = _pieces(line + b"\n")

    def work() -> None:
        splitter = RowSplitter(None)
        for chunk in chunks:
            splitter.feed(chunk)

    return work


def _lines(chunks: list[str]) -> Callable[[], None]:
    def work() -> None:
        splitter = _LineSplitter()
        for chunk in chunks:
            splitter.split((chunk,))
        splitter.flush()

    return work


def _byte_lines(chunks: list[bytes]) -> Callable[[], None]:
    def work() -> None:
        lines = _ByteLines(True, float("inf"))
        out: list[Any] = []
        for chunk in chunks:
            lines.step((chunk,), out)

    return work


def _sse(chunks: list[str]) -> Callable[[], None]:
    def work() -> None:
        parser = sse.make_parser(lambda _event: None, max_event_size=1 << 40)
        for chunk in chunks:
            parser.feed(chunk)

    return work


def _csv(chunks: list[str]) -> Callable[[], None]:
    def work() -> None:
        parser = CsvParser(",", float("inf"), True)
        out: list[Any] = []
        for chunk in chunks:
            parser.feed(chunk, out)
        parser.end(out)

    return work


def _schema_binary(size: int) -> Callable[[], None]:
    chunks = _pieces(schema_binary.encoder(S.String).encode("x" * size))

    def work() -> None:
        parser = schema_binary.parser(S.String)
        for chunk in chunks:
            parser.feed_sync(chunk)

    return work


_CASES: dict[str, Run] = {
    "rpc ndjson, one long line": lambda n: _rpc_ndjson('"' + "x" * n + '"'),
    "rpc ndjson, one long line of bytes": lambda n: _rpc_ndjson(b'"' + b"x" * n + b'"'),
    "rpc ndjson, many lines": lambda n: _rpc_ndjson("\n".join(["1"] * (n // 2))),
    "clickhouse rows, one long row": lambda n: _rows(b"x" * n),
    "split_lines, one long line": lambda n: _lines(_pieces("x" * n + "\n")),
    "split_lines, many lines in one chunk": lambda n: _lines(["\n" * n]),
    "split_lines, many CR lines in one chunk": lambda n: _lines(["\r" * n]),
    "ndjson bytes, one long line": lambda n: _byte_lines(_pieces(b" " * n + b"\n")),
    "ndjson bytes, many lines in one chunk": lambda n: _byte_lines([b"\n" * n]),
    "sse, one long line": lambda n: _sse(_pieces("data: " + "x" * n + "\n\n")),
    "sse, many lines in one chunk": lambda n: _sse(["data: x\n" * (n // 8)]),
    "csv, one long field": lambda n: _csv(_pieces("x" * n + "\n")),
    "csv, one long quoted field": lambda n: _csv(_pieces('"' + "x" * n + '"\n')),
    "schema_binary, one long frame": _schema_binary,
}


_GUARDS = {
    "clickhouse rows, one long row": guards("fd125524", "clickhouse-rows-rescanned"),
}


@pytest.mark.parametrize(
    "name",
    [pytest.param(name, marks=[_GUARDS[name]] if name in _GUARDS else []) for name in _CASES],
)
def test_a_splitter_takes_linear_time(name: str) -> None:
    # Over GUARD_FACTOR at exponent 1.5: over a step of 4 a quadratic grows at most 16x,
    # against a bound of 12 with the guard margin, and the clickhouse guard fell near it.
    assert_near_linear(
        _CASES[name], _SIZE // 4, 4 * _SIZE, factor=GUARD_FACTOR, bound=GUARD_FACTOR**1.5
    )


_LONG = 4000
"""Characters in the one long line, row or field the counted tests split into chunks."""


def _counted_rpc_ndjson(copies: Copies) -> int:
    line = '"' + "x" * _LONG + '"\n'
    parser = make_ndjson(max_buffer_size="unbounded").make_unsafe()
    for piece in _pieces(line):
        parser.decode(copies.text(piece))
    return len(line)


def _counted_lines(copies: Copies) -> int:
    data = "x" * _LONG + "\n"
    splitter = _LineSplitter()
    for piece in _pieces(data):
        splitter.split((copies.text(piece),))
    splitter.flush()
    return len(data)


def _counted_byte_lines(copies: Copies) -> int:
    data = b" " * _LONG + b"\n"
    lines = _ByteLines(True, float("inf"))
    out: list[Any] = []
    for piece in _pieces(data):
        lines.step((copies.data(piece),), out)
    return len(data)


def _counted_sse(copies: Copies) -> int:
    data = "data: " + "x" * _LONG + "\n\n"
    events: list[object] = []
    parser = sse.make_parser(events.append, max_event_size=1 << 40)
    for piece in _pieces(data):
        parser.feed(copies.text(piece))
    assert events
    return len(data)


def _counted_csv(field: str) -> Callable[[Copies], int]:
    def feed(copies: Copies) -> int:
        data = field + "\n"
        parser = CsvParser(",", float("inf"), True)
        out: list[Any] = []
        for piece in _pieces(data):
            parser.feed(copies.text(piece), out)
        parser.end(out)
        assert out
        return len(data)

    return feed


_RPC_NDJSON = guards("fd125524", "rpc-ndjson-pending-concatenated")
_SPLIT_LINES = guards("fd125524", "split-lines-pending-concatenated")
_NDJSON_BYTES = guards("fd125524", "ndjson-bytes-pending-concatenated")
_SSE = guards("fd125524", "sse-pending-concatenated")
_CSV = guards("fd125524", "csv-field-concatenated")


@pytest.mark.parametrize(
    "feed",
    [
        pytest.param(_counted_rpc_ndjson, marks=_RPC_NDJSON, id="rpc ndjson"),
        pytest.param(_counted_lines, marks=_SPLIT_LINES, id="split_lines"),
        pytest.param(_counted_byte_lines, marks=_NDJSON_BYTES, id="ndjson bytes"),
        pytest.param(_counted_sse, marks=_SSE, id="sse"),
        pytest.param(_counted_csv("x" * _LONG), marks=_CSV, id="csv field"),
        pytest.param(_counted_csv('"' + "x" * _LONG + '"'), marks=_CSV, id="csv quoted"),
    ],
)
def test_a_long_line_split_over_chunks_is_not_copied_for_each(
    feed: Callable[[Copies], int],
) -> None:
    """Counted with ``_copies``: the pending part was copied in front of each chunk's piece.
    Copies do not depend on load, which timing them did."""
    copies = Copies()
    length = feed(copies)
    assert copies.characters <= 2 * length


def test_multipart_header_values_are_joined_once() -> None:
    """A part's header block is at most 16 KiB, too small for timing to tell; its parser
    keeps the pieces of a key and value and joins them once, checked here by feeding the
    value a byte at a time."""
    parser = HeadersParser()
    value = b"form-data; name=" + b"x" * 8000
    parser.write(b"content-dis", 0)
    parser.write(b"position: ", 0)
    rest = value + b"\r\n\r\n"
    result: object = None
    for i in range(len(rest)):
        result = parser.write(rest[i : i + 1], 0)
    assert getattr(result, "headers", None) == {"content-disposition": value.decode()}
