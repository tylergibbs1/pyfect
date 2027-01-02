"""(pyfect) What a JSON-RPC server over HTTP answers to a value that is no message."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from pyfect import effect, layer
from pyfect import schema as S
from pyfect.http import router
from pyfect.http.web import WebRequest
from pyfect.rpc import RpcGroup, make
from pyfect.rpc import serialization as rs
from pyfect.rpc import server as rpc_server

_INVALID = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
_PING = {"jsonrpc": "2.0", "id": 1, "method": "Ping"}
_PONG = {"jsonrpc": "2.0", "id": 1, "result": "pong"}


class Pinged(RpcGroup):
    ping = make("Ping", success=S.String)


def _posted(body: str, serialization: layer.Layer[rs.RpcSerialization]) -> tuple[Any, int]:
    """The answer, and how often the handler ran."""
    runs: list[None] = []

    def ping(_: object) -> effect.Effect[str]:
        return effect.sync(lambda: runs.append(None)).as_("pong")

    app = (
        rpc_server.layer_http(Pinged, path="/rpc", protocol="http")
        .pipe(layer.provide(Pinged.to_layer(Pinged.handlers().handle(Pinged.ping)(ping))))
        .pipe(layer.provide(serialization))
    )

    async def main() -> list[Any]:
        made = router.to_web_handler(app, disable_logger=True)
        try:
            request = WebRequest("http://test/rpc", method="POST", body=body)
            text = await (await made.handler(request)).text()
            return [json.loads(line) for line in text.splitlines()]
        finally:
            await made.dispose()

    return asyncio.run(main()), len(runs)


@pytest.mark.parametrize(
    "serialization",
    [rs.layer_json_rpc(strict=True), rs.layer_nd_json_rpc(strict=True)],
    ids=["jsonRpc", "ndJsonRpc"],
)
def test_a_strict_server_answers_what_is_no_json_rpc_message(
    serialization: layer.Layer[rs.RpcSerialization],
) -> None:
    def posted(value: object) -> tuple[Any, int]:
        return _posted(json.dumps(value) + "\n", serialization)

    assert posted(42) == ([_INVALID], 0)
    assert posted({**_PING, "jsonrpc": "1.0"}) == ([_INVALID], 0)
    assert posted([1, _PING]) == ([[_PONG, _INVALID]], 1)
    notification = {"jsonrpc": "2.0", "method": "Ping"}
    assert posted([1, notification]) == ([[_INVALID]], 1)


def test_a_strict_server_answers_the_lines_around_one_that_is_no_message() -> None:
    lines = f"{json.dumps(_PING)}\n42\n"
    answers, runs = _posted(lines, rs.layer_nd_json_rpc(strict=True))
    assert runs == 1
    assert sorted(answers, key=str) == sorted([_PONG, _INVALID], key=str)
