"""An MCP server answers each request with the id it was sent, and each message it cannot take
with ``-32600`` and no id, batch entries included (Effect-TS/effect#11991).

Effect also refuses every fractional number (``1.5``) and every integer past 2**53, which its
``JSON.parse`` may have rounded. pyfect reads both exactly and has always answered them with the
same id, so a client may count on it: refusing them waits for 0.8.0. It refuses only a number that
Python too rounds, to a whole number the client did not send.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from oracle._mcp import StdioHarness, stdio_harness
from oracle._mcp_http import http_harness, initialize_session, server_layer

import pyfect as fx
from pyfect import testing
from pyfect.ai import mcp_protocol as P
from pyfect.http.response import HttpClientResponse

INVALID = {
    "jsonrpc": "2.0",
    "id": None,
    "error": {"code": -32600, "message": "Invalid Request"},
}

NO_ID = [
    "null",
    "true",
    "{}",
    "[]",
    "1e400",
    # Each is read as another number, which the answer named: 4503599627370496, 0, 0, 1 and
    # 9007199254740992.
    "4503599627370496.5",
    "1e-400",
    "-0.1e-99999999999999999999",
    "0.99999999999999999999",
    "9007199254740993.0",
]
ACCEPTED: dict[str, object] = {
    '"s"': "s",
    "1.0": 1,
    "1E2": 100,
    "-0.0": 0,
    "1e23": 1e23,
    "99999999999999991611392.0": 1e23,
    "9.9999999999999992e+22": 1e23,
    "1.5": 1.5,
    "0.1": 0.1,
    "0.10000000000000000555": 0.1,
    "9007199254740993": 9007199254740993,
}


def _ping(id: str, extra: str = "") -> str:
    return f'{{"jsonrpc":"2.0","id":{id},"method":"ping"{extra}}}'


def _answered(id: object) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id, "result": {}}


@testing.effect
def test_rejects_invalid_request_ids_without_closing_the_session():
    """rejects invalid and unsafe request IDs without closing the session"""
    stdio = yield from stdio_harness(P.v2025_11_25)
    yield from stdio.initialize()
    for id in NO_ID:
        yield from stdio.send_raw(_ping(id))
        assert (yield from stdio.receive()) == INVALID, id
    for id, read in ACCEPTED.items():
        yield from stdio.send_raw(_ping(id))
        assert (yield from stdio.receive()) == _answered(read), id


@testing.effect
def test_only_the_id_of_the_request_is_checked():
    stdio = yield from stdio_harness(P.v2025_11_25)
    yield from stdio.initialize()
    nested = ',"params":{"_meta":{"id":4503599627370496.5}}'
    for id in ("7", "7.0"):
        yield from stdio.send_raw(_ping(id, nested))
        assert (yield from stdio.receive()) == _answered(7)


def _body(response: HttpClientResponse) -> fx.Effect[Any]:
    return response.text.map(
        lambda text: json.loads(text.removeprefix("data: ")) if text else None
    ).or_die()


def _post(protocol: P.AnyProtocolAdapter, *texts: str) -> list[tuple[int, Any]]:
    """The status and JSON body of each POST in one session, ``None`` for an empty one."""

    @fx.gen
    def run():
        http = yield from http_harness(server_layer("Ids", (protocol,)))
        headers = yield from initialize_session(http, protocol)
        answers: list[tuple[int, Any]] = []
        for text in texts:
            response = yield from http.post_text(text, headers)
            answers.append((response.status, (yield from _body(response))))
        return answers

    return fx.run_blocking(fx.scoped(run))


@pytest.mark.parametrize("extra", ["", ',"result":{}'], ids=["", "with a result"])
def test_a_post_with_an_invalid_request_id_is_answered(extra: str) -> None:
    """A ``result`` member does not turn a request into a response: with one, a request whose id
    was ``null`` got an empty 202."""
    answers = _post(P.v2025_11_25, *(_ping(id, extra) for id in NO_ID))
    assert dict(zip(NO_ID, answers, strict=True)) == dict.fromkeys(NO_ID, (200, INVALID))


def test_a_post_with_a_valid_request_id_is_answered_with_it() -> None:
    answers = _post(P.v2025_11_25, *map(_ping, ACCEPTED))
    assert answers == [(200, _answered(id)) for id in ACCEPTED.values()]


INVALID_ENTRIES = [_ping("null"), _ping("4503599627370496.5"), "1"]
VALID_ENTRIES = [_ping("3"), _ping('"invalid/json-rpc-request/0"')]
VALID_ANSWERS = [_answered(3), _answered("invalid/json-rpc-request/0")]


def _batch(*entries: str) -> str:
    return f"[{','.join(entries)}]"


def _same_members(answers: Any, expected: list[Any]) -> bool:
    return sorted(map(json.dumps, answers)) == sorted(map(json.dumps, expected))


def _batched(stdio: StdioHarness, *entries: str) -> fx.Effect[Any]:
    return stdio.send_raw(_batch(*entries)).and_then(
        stdio.stdout.take().or_die().timeout("1 second").or_die()
    )


@testing.live
def test_answers_invalid_batch_entries_in_the_batch_response_over_stdio():
    """MUST answer invalid batch entries in the batch response over stdio"""
    stdio = yield from stdio_harness(P.v2025_03_26)
    yield from stdio.initialize()
    answers = yield from _batched(stdio, *INVALID_ENTRIES, *VALID_ENTRIES)
    assert _same_members(answers, [INVALID] * 3 + VALID_ANSWERS)
    assert (yield from _batched(stdio, *INVALID_ENTRIES)) == [INVALID] * 3
    # This one was never answered.
    assert (yield from _batched(stdio, "1", '"x"', "null")) == [INVALID] * 3


def test_answers_invalid_batch_entries_in_the_batch_response_over_http() -> None:
    """MUST answer invalid batch entries in the batch response"""
    notification = '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    mixed, *invalid, accepted = _post(
        P.v2025_03_26,
        _batch(*VALID_ENTRIES, *INVALID_ENTRIES),
        _batch("1", "2"),
        _batch(notification, '{"jsonrpc":"2.0"}'),
        _batch(notification),
    )
    assert mixed[0] == 200
    assert _same_members(mixed[1], VALID_ANSWERS + [INVALID] * 3)
    # Both got an empty 202, as a batch of notifications does.
    assert invalid == [(200, [INVALID] * 2), (200, [INVALID])]
    assert accepted == (202, None)
