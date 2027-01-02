"""(pyfect) Every line decoder can bound the memory a peer that never sends a line break
takes.

``split_lines`` and the NDJSON decoders hold a line until its break arrives, so a peer
sending text without one (a TCP client, a child process) grew the reader's memory without
bound: 32 MiB without a newline peaked at 64 MiB. As in Effect they stay unbounded by default;
each takes an opt-in limit, checked here against input that never ends, so a decoder that
buffered past its limit would never finish. The MCP stdio server has Effect's 16 MiB limit
(NDJSON-RPC framing) built in.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pyfect as fx
from pyfect import sink, stream, testing
from pyfect.channel import LineTooLongError
from pyfect.encoding import ndjson
from pyfect.encoding.ndjson import NdjsonError

_CHUNK = "x" * 1024
_LIMIT = 64 * 1024


def _endless_text() -> stream.Stream[str]:
    return stream.succeed(_CHUNK).forever()


def _endless_bytes() -> stream.Stream[bytes]:
    return stream.succeed(_CHUNK.encode()).forever()


@testing.effect
def test_stream_split_lines_within_fails_a_line_past_its_limit():
    """(pyfect) Stream.split_lines_within fails a line without a break once it passes the
    limit"""
    error = yield from _endless_text().split_lines_within(_LIMIT).run_drain().flip()
    assert isinstance(error, LineTooLongError)
    assert error.max_length == _LIMIT


@testing.effect
def test_stream_split_lines_within_keeps_lines_up_to_the_limit():
    """(pyfect) Stream.split_lines_within writes lines of up to the limit as split_lines
    does"""
    text = stream.make("a" * 8 + "\nbb", "\r\n", "c")
    lines = yield from text.split_lines_within(8).run_collect()
    assert list(lines) == ["a" * 8, "bb", "c"]


def _too_large(error: Any) -> None:
    assert isinstance(error, NdjsonError)
    assert error.reason == "LineTooLarge"


@testing.effect
def test_ndjson_decode_string_fails_a_line_past_max_line_length():
    """(pyfect) ndjson.decode_string(max_line_length=) fails a line without a break once it
    passes the limit"""
    decoded = _endless_text().pipe_through_channel(ndjson.decode_string(max_line_length=_LIMIT))
    _too_large((yield from decoded.run_drain().flip()))


@testing.effect
def test_ndjson_duplex_string_and_schema_take_max_line_length():
    """(pyfect) the text NDJSON schema decoder fails a line past max_line_length"""
    from pyfect import schema as S

    decoded = _endless_text().pipe_through_channel(
        ndjson.decode_schema_string(S.Any, max_line_length=_LIMIT)
    )
    _too_large((yield from decoded.run_drain().flip()))


@testing.effect
def test_ndjson_decode_fails_a_line_past_max_line_bytes():
    """(pyfect) ndjson.decode(max_line_bytes=) fails a line without a break once it passes
    the limit"""
    decoded = _endless_bytes().pipe_through_channel(ndjson.decode(max_line_bytes=_LIMIT))
    _too_large((yield from decoded.run_drain().flip()))


@testing.effect
def test_ndjson_decode_string_keeps_lines_up_to_the_limit():
    """(pyfect) ndjson.decode_string(max_line_length=) parses lines of up to the limit"""
    text = stream.make('{"a":', "1}\n[2]")
    values = yield from text.pipe_through_channel(
        ndjson.decode_string(max_line_length=7)
    ).run_collect()
    assert list(values) == [{"a": 1}, [2]]


def test_mcp_stdio_server_answers_a_line_past_16_mib_before_it_ends():
    """(pyfect) the MCP stdio server refuses a line once 16 MiB of it has arrived (Effect's
    NDJSON-RPC max_buffer_size), instead of holding it until it ends"""
    from pyfect import stdio
    from pyfect.ai import mcp_protocol as P
    from pyfect.ai import mcp_server as M

    endless = stream.succeed(b"x" * (1024 * 1024)).forever()
    answered = fx.Deferred[str | bytes]()

    def stdout(*, end_on_done: bool = False) -> stdio.Output:
        def write(chunk: str | bytes) -> fx.Effect[None]:
            return answered.succeed(chunk).as_void()

        return cast("stdio.Output", sink.for_each(write))

    serving = (
        M.run_stdio(name="test-server", version="1.0.0", protocols=(P.v2025_11_25,))
        .pipe(fx.provide_service(M.McpServer, fx.run_blocking(fx.scoped(M.make()))))
        .pipe(fx.provide(stdio.layer_test(stdin=endless, stdout=stdout)))
    )
    exit_ = fx.run_blocking(
        answered.wait().race_first(serving.and_then(fx.never)).timeout("1 minute").exit()
    )
    assert isinstance(exit_, fx.Success), exit_.cause.pretty()
    assert json.loads(exit_.value) == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
