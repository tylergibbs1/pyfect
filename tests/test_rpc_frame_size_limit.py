"""A message over a serialization's size limit fails the call it belongs to, and the other calls
of its connection go on (Effect-TS/effect#11685).

As in Effect, SchemaBinary refuses such a message where it is written. A peer with another limit
may still send one: Effect then ends the connection, while pyfect's reader passes the message over
and fails the call it names.
"""

# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal, TypedDict

import pytest

import pyfect as fx
from pyfect import clock, effect, layer, schedule, sink, stream
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect._core import Effect
from pyfect.http import live_server, router
from pyfect.http.server import HttpServer
from pyfect.layer import Layer
from pyfect.net.net_address import SocketAddress, UnixPathAddress
from pyfect.queue import Queue
from pyfect.rpc import RpcClientError, RpcGroup, make
from pyfect.rpc import client as rpc_client
from pyfect.rpc import serialization as rs
from pyfect.rpc import server as rpc_server
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc._receiver import Receiver
from pyfect.rpc.client import ClientProtocol
from pyfect.rpc.client_error import RpcClientDefect
from pyfect.rpc.serialization import MaxBufferSizeExceeded, RpcSerialization
from pyfect.socket import (
    CloseEvent,
    Reader,
    Socket,
    SocketCloseError,
    SocketError,
    SocketService,
    Writer,
    layer_net,
    ws,
)
from pyfect.socket import make as socket_make
from pyfect.socket import server as socket_server
from pyfect.socket.server import SocketServer
from pyfect.stdio import layer_test

LIMIT = 1024
BIG = "x" * (3 * LIMIT)

type Limit = int | Literal["unbounded"]
type Transport = Literal["tcp", "ws", "http"]


class Text(TypedDict):
    text: str


class Group(RpcGroup):
    ticker = make("Ticker", success=S.Number, stream=True)
    big = make("Big", success=S.String)
    big_stream = make("BigStream", success=S.String, stream=True)
    echo = make("Echo", payload=S.Struct(Text), success=S.String)


def _ndjson(limit: Limit) -> Layer[Any]:
    return rs.layer_ndjson_with(max_buffer_size=limit)


def _schema_binary(limit: Limit) -> Layer[Any]:
    return rs.layer_schema_binary(max_frame_size=limit)


FORMATS: dict[str, Callable[[Limit], Layer[Any]]] = {
    "SchemaBinary": _schema_binary,
    "ndjson": _ndjson,
}


def _handlers(on_stream_end: Effect[None]) -> Layer[Any, Any, Any]:
    return Group.to_layer(
        Group.handlers()
        .handle(Group.ticker)(lambda _: stream.from_schedule(schedule.spaced("20 millis")))
        .handle(Group.big)(lambda _: effect.succeed(BIG))
        .handle(Group.big_stream)(
            lambda _: stream.make(BIG).concat(stream.never).ensuring(on_stream_end)
        )
        .handle(Group.echo)(lambda request: effect.succeed(request.payload["text"]))
    )


def _port(address: SocketAddress) -> int:
    assert not isinstance(address, UnixPathAddress)
    return address.port


def _tcp(server: Layer[Any, Any, Any]) -> tuple[Layer[Any, Any, Any], Layer[Any, Any, Any]]:
    served = server.pipe(layer.provide_merge(rpc_server.layer_protocol_socket_server)).pipe(
        layer.provide_merge(socket_server.layer(0, "127.0.0.1"))
    )
    connect = SocketServer().map(lambda s: layer_net(_port(s.address), "127.0.0.1"))
    return served, _over(layer.unwrap(connect))


def _over(socket: Layer[Any, Any, Any]) -> Layer[Any, Any, Any]:
    return rpc_client.layer_protocol_socket().pipe(layer.provide(socket))


def _http(server: Layer[Any, Any, Any]) -> tuple[Layer[Any, Any, Any], Layer[Any, Any, Any]]:
    """Calls made together share one POST."""
    routes = server.pipe(layer.provide_merge(rpc_server.layer_protocol_http("/rpc")))
    served = router.serve(routes, disable_logger=True, disable_listen_log=True).pipe(
        layer.provide_merge(live_server.layer_test())
    )
    return served, rpc_client.layer_protocol_http(
        "",
        transform_client=lambda client: client.map_request(lambda r: r.append_url("/rpc")),
        batch=rpc_client.Batch("20 millis"),
    )


def _ws(server: Layer[Any, Any, Any]) -> tuple[Layer[Any, Any, Any], Layer[Any, Any, Any]]:
    routes = server.pipe(layer.provide_merge(rpc_server.layer_protocol_websocket("/rpc")))
    served = router.serve(routes, disable_logger=True, disable_listen_log=True).pipe(
        layer.provide_merge(live_server.layer_test())
    )
    connect = HttpServer().map(
        lambda s: ws.layer_web_socket(f"ws://127.0.0.1:{_port(s.address)}/rpc")
    )
    return served, _over(layer.unwrap(connect))


TRANSPORTS = {"tcp": _tcp, "ws": _ws, "http": _http}


def _refused_by_its_writer(name: str, writer: Limit) -> bool:
    """SchemaBinary limits what a side writes too, ndjson only what it reads."""
    return name == "SchemaBinary" and writer == LIMIT


def _connected(
    transport: Transport,
    server: Layer[Any],
    client: Layer[Any],
    body: Callable[[Group], Any],
    on_stream_end: Effect[None] = effect.succeed(None),  # noqa: B008
) -> Any:
    """``body`` run with a client of ``Group``, each side on a serialization of its own."""
    serving = rpc_server.layer(Group).pipe(layer.provide(_handlers(on_stream_end)))
    served, connected = TRANSPORTS[transport](serving)
    protocol = connected.pipe(layer.provide(client)).pipe(
        layer.provide_merge(served.pipe(layer.provide(server)))
    )

    @effect.gen
    def run():
        return (yield from body((yield from rpc_client.make(Group))))

    program: Effect[Any, Any, Any] = fx.scoped(run).pipe(fx.provide(protocol))
    return fx.run_blocking(program.timeout("30 seconds").or_die())


def _too_large(call: Effect[Any, Any, Any]) -> Effect[object]:
    """What ``call`` failed with, which says the limit and comes well before the client's ping
    times out."""

    @effect.gen
    def run():
        exit = yield from call.timeout_or_else("2 seconds", lambda: effect.die("stalled")).exit()
        assert isinstance(exit, Exit.Failure)
        error = exit.cause.squash()
        reason = error.reason if isinstance(error, RpcClientError) else None
        told = reason.cause if isinstance(reason, RpcClientDefect) else error
        assert f"maximum size of {LIMIT}" in str(told)
        return error

    return run


@pytest.mark.parametrize("transport", ["tcp", "ws"])
@pytest.mark.parametrize("name", list(FORMATS))
@pytest.mark.parametrize(
    ("server", "client"),
    [(LIMIT, LIMIT), ("unbounded", LIMIT), (LIMIT, "unbounded")],
    ids=["both limited", "client limited", "server limited"],
)
def test_a_frame_over_the_limit_fails_only_its_own_call(
    server: Limit, client: Limit, name: str, transport: Transport
) -> None:
    """a frame over the limit fails only its own call"""
    stream_ended = fx.Deferred[None]()

    def body(rpc: Group):
        ticks: list[float] = []
        ticker = (
            yield from rpc.ticker()
            .run_for_each(lambda tick: effect.sync(lambda: ticks.append(tick)))
            .fork()
        )
        ticked = effect.suspend(
            lambda: effect.succeed(None) if len(ticks) >= 2 else effect.fail("not yet")
        )
        yield from ticked.retry(schedule=schedule.spaced("10 millis"), times=400)
        never_sent = _refused_by_its_writer(name, server)
        if client == LIMIT or never_sent:
            replied = yield from _too_large(rpc.big())
            assert isinstance(replied, RpcClientError) != never_sent
            streamed = yield from _too_large(rpc.big_stream().run_drain())
            assert isinstance(streamed, RpcClientError) != never_sent
            # The stream that was sending it ends too.
            yield from stream_ended.wait().timeout("5 seconds")
        if server == LIMIT or _refused_by_its_writer(name, client):
            yield from _too_large(rpc.echo({"text": BIG}))
        assert (yield from rpc.echo({"text": "ok"})) == "ok"
        ticks.clear()
        yield from ticked.retry(schedule=schedule.spaced("10 millis"), times=400)
        assert ticker.poll_unsafe() is None, "the ticker must still be running"

    format_ = FORMATS[name]
    _connected(
        transport, format_(server), format_(client), body, stream_ended.succeed(None).as_void()
    )


def test_a_side_may_send_longer_ndjson_lines_than_it_reads() -> None:
    """A server with a small limit answers a client that raised its own with more than the server
    would read, and the other way round."""

    def big_reply(rpc: Group):
        assert (yield from rpc.big()) == BIG
        assert (yield from rpc.big_stream().take(1).run_collect()) == [BIG]

    def big_request(rpc: Group):
        yield from rpc.echo.discard({"text": BIG})

    _connected("tcp", _ndjson(LIMIT), _ndjson("unbounded"), big_reply)
    _connected("tcp", _ndjson("unbounded"), _ndjson(LIMIT), big_request)


@pytest.mark.parametrize(
    ("name", "limited", "too_large"),
    [
        ("ndjson", "server", "request"),
        ("ndjson", "client", "reply"),
        ("SchemaBinary", "server", "request"),
        ("SchemaBinary", "client", "reply"),
        # Refused by the side that writes it.
        ("SchemaBinary", "client", "request"),
        ("SchemaBinary", "server", "reply"),
    ],
)
def test_a_message_over_the_limit_fails_only_its_own_call_of_an_http_batch(
    name: str, limited: str, too_large: str
) -> None:
    """One POST holds the calls of a batch, and its response their replies."""

    def body(rpc: Group):
        big = rpc.echo({"text": BIG}) if too_large == "request" else rpc.big()
        around = [rpc.echo({"text": "before"}), big.exit(), rpc.echo({"text": "after"})]
        before, _, after = yield from fx.all(around, concurrency="unbounded")
        assert (before, after) == ("before", "after")
        yield from _too_large(big)

    def format_(side: str) -> Layer[Any]:
        return FORMATS[name](LIMIT if side == limited else "unbounded")

    _connected("http", format_("server"), format_("client"), body)


@pytest.mark.parametrize(
    ("name", "server", "client"),
    [
        ("ndjson", "unbounded", LIMIT),
        ("SchemaBinary", "unbounded", LIMIT),
        ("SchemaBinary", LIMIT, "unbounded"),
    ],
)
def test_a_stream_chunk_over_the_limit_over_http_ends_the_stream_on_the_server(
    name: str, server: Limit, client: Limit
) -> None:
    stream_ended = fx.Deferred[None]()

    def body(rpc: Group):
        yield from _too_large(rpc.big_stream().run_drain())
        yield from stream_ended.wait().timeout("5 seconds")

    ended = stream_ended.succeed(None).as_void()
    _connected("http", FORMATS[name](server), FORMATS[name](client), body, ended)


@pytest.mark.parametrize("name", list(FORMATS))
def test_a_request_over_the_limit_of_a_stdio_server_is_answered_on_its_own(name: str) -> None:
    """A defect, as was sent, would have failed every call of the client."""
    serialization = SERIALIZATIONS[name]("unbounded")
    output: list[bytes] = []

    def write(data: str | bytes) -> Effect[None]:
        return effect.sync(lambda: output.append(data.encode() if isinstance(data, str) else data))

    def request(id: str, text: str) -> dict[str, Any]:
        payload = S.encode_sync(serialization.codec_for(S.Struct(Text)))({"text": text})
        return {"_tag": "Request", "id": id, "tag": "Echo", "payload": payload, "headers": []}

    stdin = _encoded(serialization, request("1", BIG), request("2", "ok"))
    served = (
        rpc_server.layer(Group)
        .pipe(layer.provide(_handlers(effect.void)))
        .pipe(layer.provide(rpc_server.layer_protocol_stdio))
        .pipe(layer.provide(FORMATS[name](LIMIT)))
        .pipe(
            layer.provide(
                layer_test(stdin=stream.make(stdin), stdout=lambda **_: sink.for_each(write))
            )
        )
    )
    fx.run_blocking_exit(served.launch().timeout("5 seconds"))
    replies: list[Any] = serialization.make_unsafe().decode(b"".join(output))
    decode = S.decode_unknown_sync(serialization.codec_for(S.Exit(S.String, S.Never, S.Defect())))
    exits = {reply["requestId"]: decode(reply["exit"]) for reply in replies}
    assert exits["2"] == Exit.succeed("ok")
    assert f"maximum size of {LIMIT}" in str(exits["1"].cause.squash())


# --- one receiver ----------------------------------------------------------------------

SERIALIZATIONS: dict[str, Callable[[Limit], rs.RpcSerializationService]] = {
    "SchemaBinary": lambda limit: rs.make_schema_binary(max_frame_size=limit),
    "ndjson": lambda limit: rs.make_ndjson(max_buffer_size=limit),
}


def _encoded(serialization: rs.RpcSerializationService, *messages: dict[str, Any]) -> bytes:
    parser = serialization.make_unsafe()
    frames = [parser.encode(message) for message in messages]
    return b"".join(f.encode() if isinstance(f, str) else f or b"" for f in frames)


def _text(serialization: rs.RpcSerializationService, text: str) -> Any:
    return S.encode_sync(serialization.codec_for(S.String))(text)


@pytest.mark.parametrize("name", list(SERIALIZATIONS))
@pytest.mark.parametrize("step", [1, 7, 100, 1 << 20])
def test_what_is_too_large_is_named_in_its_place_however_the_data_is_split(
    step: int, name: str
) -> None:
    serialization = SERIALIZATIONS[name]("unbounded")
    big = _text(serialization, BIG)
    small = _text(serialization, "ok")
    data = _encoded(
        serialization,
        {"_tag": "Ping"},
        {"_tag": "Request", "id": "7", "tag": "Echo", "payload": big, "headers": []},
        {"_tag": "Chunk", "requestId": 8, "values": big},
        {"_tag": "Exit", "requestId": "9", "exit": small},
        {"_tag": "Exit", "requestId": "10", "exit": big},
        {"_tag": "Ping"},
    )
    receiver = Receiver(SERIALIZATIONS[name](LIMIT))
    received = [
        item for at in range(0, len(data), step) for item in receiver.receive(data[at : at + step])
    ]
    assert [
        (item.tag, item.request_id) if isinstance(item, TooLarge) else item for item in received
    ] == [
        {"_tag": "Ping"},
        ("Request", "7"),
        ("Chunk", 8),
        {"_tag": "Exit", "requestId": "9", "exit": small},
        ("Exit", "10"),
        {"_tag": "Ping"},
    ]


def test_a_frame_over_the_limit_that_names_no_request_is_reported_with_the_frame_before_it() -> (
    None
):
    serialization = rs.make_schema_binary()
    receiver = Receiver(rs.make_schema_binary(max_frame_size=32))
    defect = {"_tag": "Defect", "defect": _text(serialization, BIG)}
    ping, lost = receiver.receive(_encoded(serialization, {"_tag": "Ping"}, defect))
    # The peer may send nothing more, so this cannot wait for the next read.
    assert ping == {"_tag": "Ping"}
    assert isinstance(lost, Undecodable)
    assert isinstance(lost.error, MaxBufferSizeExceeded)
    assert lost.is_last


# --- a connection that lost its place --------------------------------------------------


def _scripted(chunks: Sequence[str | bytes]) -> tuple[SocketService, list[Any], list[Any]]:
    """A socket that reads ``chunks`` and then ends, what of them was read, and what was
    written to it."""
    left = list(chunks)
    read: list[Any] = []
    written: list[Any] = []
    ended = SocketError(reason=SocketCloseError(code=1000))

    def pull() -> Effect[tuple[str | bytes], SocketError]:
        if not left or any(isinstance(chunk, CloseEvent) for chunk in written):
            return effect.fail(ended)
        read.append(left.pop(0))
        return effect.succeed((read[-1],))

    def write(chunk: Any) -> Effect[None]:
        return effect.sync(lambda: written.append(chunk))

    reader = Reader(effect.suspend(pull))
    writer = Writer(write, lambda all_: effect.sync(lambda: written.extend(all_)))
    return socket_make(effect.succeed(reader), effect.succeed(writer)), read, written


def _serve(serialization: rs.RpcSerializationService, socket: SocketService) -> list[Any]:
    """Serves the one connection to its end: the messages the server was handed."""
    handled: list[Any] = []

    @effect.gen
    def run():
        made = yield from rpc_server.make_socket_protocol()
        yield from made.protocol.run(
            lambda _, message: effect.sync(lambda: handled.append(message))
        ).fork_scoped(start_immediately=True)
        yield from fx.scoped(made.on_socket(socket, ())).timeout("2 seconds").or_die()

    fx.run_blocking(fx.scoped(run).pipe(effect.provide_service(RpcSerialization, serialization)))
    return handled


@pytest.mark.parametrize("json_rpc", [False, True], ids=["ndjson", "JSON-RPC"])
def test_the_server_closes_a_socket_over_the_buffer_limit(json_rpc: bool) -> None:
    """closes a socket over the buffer limit, even if its defect cannot be sent"""
    serialization = (
        rs.nd_json_rpc(max_buffer_size=4) if json_rpc else rs.make_ndjson(max_buffer_size=4)
    )
    socket, read, written = _scripted(["12", "34", "5", '{"_tag":"Ping"}\n'])
    assert _serve(serialization, socket) == []
    assert read == ["12", "34", "5"]
    assert [type(chunk) for chunk in written] == [CloseEvent]
    assert written[0].code == 1009


def test_the_server_ends_a_connection_whose_frames_it_can_no_longer_read() -> None:
    """A frame of another protocol spends the parser: the connection stayed open, and answered
    every later request with a defect."""
    serialization = rs.make_schema_binary()
    ping = _encoded(serialization, {"_tag": "Ping"})
    socket, read, written = _scripted([ping, b"\x03abc", ping])
    assert [message["_tag"] for message in _serve(serialization, socket)] == ["Ping"]
    assert read == [ping, b"\x03abc"]
    defect, *rest = written
    assert rest == []
    (answered,) = serialization.make_unsafe().decode(defect)
    assert isinstance(answered, dict)
    assert answered["_tag"] == "Defect"


@pytest.mark.parametrize("name", list(SERIALIZATIONS))
def test_a_client_reconnects_after_a_frame_over_the_limit_that_names_no_request(name: str) -> None:
    serialization = SERIALIZATIONS[name](LIMIT)
    defect = {"_tag": "Defect", "defect": _text(serialization, BIG)}
    opened: list[Queue[bytes]] = []

    def body():
        requested = yield from Queue[dict[str, Any]].unbounded()

        @effect.gen
        def open_reader():
            frames = yield from Queue[bytes].unbounded()
            opened.append(frames)
            return Reader(frames.take().map(lambda frame: (frame,)))

        def write(data: Any) -> Effect[None]:
            if isinstance(data, CloseEvent):
                closes.append(data.code)
                return effect.void
            for message in serialization.make_unsafe().decode(data):
                if isinstance(message, dict) and message["_tag"] == "Request":
                    requested.offer_unsafe(message)
            return effect.void

        closes: list[int] = []
        socket = socket_make(
            open_reader, effect.succeed(Writer(write, lambda all_: write(all_[0])))
        )
        protocol = yield from (
            rpc_client.make_protocol_socket(
                rpc_client.SocketOptions(retry_policy=schedule.spaced("1 millis"))
            )
            .pipe(effect.provide_service(Socket, socket))
            .pipe(effect.provide_service(RpcSerialization, serialization))
        )
        client = yield from rpc_client.make(Group).pipe(
            effect.provide_service(ClientProtocol, protocol)
        )
        lost = yield from client.echo({"text": "lost"}).fork()
        yield from requested.take()
        yield from opened[0].offer(_encoded(SERIALIZATIONS[name]("unbounded"), defect))
        yield from _too_large(lost.join())
        assert closes == [1009]
        yield from clock.sleep("50 millis")
        assert len(opened) == 2
        kept = yield from client.echo({"text": "kept"}).fork()
        request = yield from requested.take()
        exit = S.encode_sync(serialization.codec_for(S.Exit(S.String, S.Never, S.Defect())))(
            Exit.succeed("kept")
        )
        reply = {"_tag": "Exit", "requestId": request["id"], "exit": exit}
        yield from opened[1].offer(_encoded(serialization, reply))
        assert (yield from kept.join()) == "kept"

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())
