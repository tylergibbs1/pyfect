"""A cluster message over the size limit fails its call once: sent again it would be as large, so
"runner unavailable", which the sender answers by sending again, never ended (part of
Effect-TS/effect#11685).

``test_a_message_an_end_refuses...`` ports "a frame the other end of the runner link rejects
fails the call" of ``node/test/cluster/SocketRunner.test.ts``."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import replace
from typing import Any, TypedDict

import pytest

import pyfect as fx
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import (
    cluster_socket,
    message_storage,
    runner_address,
    runner_health,
    runner_storage,
    sharding_config,
    socket_runner,
)
from pyfect.cluster.cluster_schema import Persisted
from pyfect.cluster.entity import Entity
from pyfect.cluster.runners import _rpc
from pyfect.cluster.sharding_config import DEFAULTS, ShardingConfigService
from pyfect.context import Context
from pyfect.layer import Layer
from pyfect.net.net_address import InetAddressV4
from pyfect.rpc import make as make_rpc
from pyfect.rpc import serialization
from pyfect.rpc.client_error import RpcClientDefect, RpcClientError
from pyfect.rpc.serialization import MaxBufferSizeExceeded, MaxFrameSize, RpcSerialization
from pyfect.socket import SocketCloseError, SocketReadError
from pyfect.socket import server as socket_server
from pyfect.socket.server import SocketServer

_HOST = "127.0.0.1"
_LIMIT = 1024
_BIG = "x" * 2 * _LIMIT


class TextPayload(TypedDict):
    text: str


class Texts(Entity, type="SizeLimitTexts", rpc_annotations=Context.make(Persisted, False)):
    big = make_rpc("Big", success=S.String)
    chunks = make_rpc("Chunks", success=S.String, stream=True)
    echo = make_rpc("Echo", payload=S.Struct(TextPayload), success=S.String)
    stored = make_rpc("Stored", payload=S.Struct(TextPayload), success=S.String).annotate(
        Persisted, True
    )


def _binary(limit: MaxFrameSize) -> Layer[RpcSerialization]:
    return serialization.layer_schema_binary(max_frame_size=limit)


def _ndjson(limit: MaxFrameSize) -> Layer[RpcSerialization]:
    return serialization.layer_ndjson_with(max_buffer_size=limit)


def _config(port: int) -> Layer[Any]:
    config: ShardingConfigService = replace(
        DEFAULTS,
        runner_address=runner_address.make(_HOST, port),
        runner_listen_address=runner_address.make(_HOST, port),
        entity_termination_timeout=fx.duration.zero,
        entity_message_poll_interval=fx.duration.millis(200),
        entity_reply_poll_interval=fx.duration.millis(100),
        send_retry_interval=fx.duration.millis(20),
    )
    return sharding_config.layer(config)


_storage = fx.layer.merge(runner_storage.layer_memory, message_storage.layer_memory).pipe(
    fx.layer.provide(sharding_config.layer_defaults)
)


def _start_runner(wire: Layer[RpcSerialization], runs: list[str]) -> fx.Effect[int, Any, Any]:
    def answer(name: str) -> fx.Effect[str]:
        return fx.sync(lambda: runs.append(name)).as_(_BIG)

    handlers = (
        Texts.handlers()
        .handle(Texts.big)(lambda _: answer("Big"))
        .handle(Texts.chunks)(lambda _: fx.stream.from_effect(answer("Chunks")))
        .handle(Texts.echo)(lambda request: fx.succeed(request.payload["text"]))
        .handle(Texts.stored)(lambda request: fx.succeed(request.payload["text"]))
    )

    @fx.gen
    def start():
        server = yield from socket_server.make(0, _HOST)
        address = server.address
        assert isinstance(address, InetAddressV4)
        yield from (
            Texts.to_layer(handlers)
            .pipe(fx.layer.provide_merge(socket_runner.layer))
            .pipe(fx.layer.provide(runner_health.layer_noop))
            .pipe(fx.layer.provide(fx.layer.succeed(SocketServer, server)))
            .pipe(fx.layer.provide(cluster_socket.layer_client_protocol))
            .pipe(fx.layer.provide(_config(address.port)))
            .pipe(fx.layer.provide(wire))
            .build()
        )
        return address.port

    return start


def _sender(port: int, wire: Layer[RpcSerialization]) -> Layer[Any, Any, Any]:
    return (
        socket_runner.layer_client_only.pipe(fx.layer.provide(cluster_socket.layer_client_protocol))
        .pipe(fx.layer.provide(_config(port)))
        .pipe(fx.layer.provide(wire))
    )


_CALLS: dict[str, Callable[[Any], fx.Effect[Any, Any, Any]]] = {
    "reply": lambda client: client.big(),
    "chunk": lambda client: client.chunks().run_collect(),
    "request": lambda client: client.echo({"text": _BIG}),
}


@pytest.mark.parametrize("writer_limit", ["unbounded", _LIMIT])
@pytest.mark.parametrize("wire", [_binary, _ndjson], ids=["binary", "ndjson"])
@pytest.mark.parametrize("too_large", _CALLS)
@testing.live
def test_a_message_an_end_refuses_as_too_large_fails_the_call(
    wire: Any, too_large: str, writer_limit: MaxFrameSize
):
    runs: list[str] = []
    is_request = too_large == "request"

    def body() -> Generator[fx.Effect[Any, Any, Any], Any]:
        port = yield from _start_runner(wire(_LIMIT if is_request else writer_limit), runs)

        @fx.gen
        def call():
            make_client = yield from Texts.client()
            client = make_client("one")
            exit = yield from _CALLS[too_large](client).timeout("3 seconds").exit()
            assert isinstance(exit, Exit.Failure)
            assert f"{_LIMIT}" in str(exit.cause.squash()), "the caller learns of the limit"
            assert (yield from client.echo({"text": "small"})) == "small"

        sender = _sender(port, wire(writer_limit if is_request else _LIMIT))
        yield from fx.scoped(call.pipe(fx.provide(sender)))
        assert len(runs) == (0 if is_request else 1), "the handler ran again"

    yield from fx.gen(body).pipe(fx.provide(_storage))


@pytest.mark.parametrize("sender_limit", ["unbounded", _LIMIT])
@pytest.mark.parametrize("discard", [False, True], ids=["waiting", "discarded"])
@pytest.mark.parametrize("wire", [_binary, _ndjson], ids=["binary", "ndjson"])
@testing.live
def test_a_stored_request_too_large_to_send_is_read_from_storage(
    wire: Any, discard: bool, sender_limit: MaxFrameSize
):
    """Its runner is only told that it is there."""

    def body() -> Generator[fx.Effect[Any, Any, Any], Any]:
        port = yield from _start_runner(wire(_LIMIT), [])

        @fx.gen
        def call():
            make_client = yield from Texts.client()
            # Answered, so the sender knows which runner to tell.
            assert (yield from make_client("one").echo({"text": "small"})) == "small"
            stored = make_client("one").stored
            if discard:
                yield from stored.discard({"text": _BIG})
            else:
                assert (yield from stored({"text": _BIG}).timeout("3 seconds")) == _BIG

        yield from fx.scoped(call.pipe(fx.provide(_sender(port, wire(sender_limit)))))

    yield from fx.gen(body).pipe(fx.provide(_storage))


_EXCEEDED = MaxBufferSizeExceeded(_LIMIT)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (RpcClientDefect(message="Error decoding message", cause=_EXCEEDED), True),
        (SocketReadError(cause=_EXCEEDED), True),
        # What a runner of an earlier release, or Effect's, closes a WebSocket with.
        (SocketCloseError(code=1009), True),
        (SocketCloseError(code=1006), False),
        (SocketReadError(cause=OSError("reset")), False),
        (RpcClientDefect(message="Error decoding message", cause=ValueError("bad")), False),
    ],
)
def test_which_transport_errors_say_that_a_message_was_too_large(reason: Any, expected: bool):
    assert _rpc.is_too_large(RpcClientError(reason=reason)) is expected
