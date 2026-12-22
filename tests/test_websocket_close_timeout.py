"""A WebSocket peer that does not answer the server's close frame is dropped after the close
timeout (Effect-TS/effect#11697).

Ports that change's tests, "shuts down $peer WebSockets ($timeout)" of ``NodeHttpServer.test.ts``
and "releases a WebSocket that does not answer the close frame" of ``NodeSocket.test.ts``, and
holds the servers Effect does not have to the same. Effect's default is 500 ms, which these set.
"""

from __future__ import annotations

import asyncio
import base64
import os
import socket
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

import pytest
from _timing import wait_until
from websockets.sync.client import ClientConnection, connect

import pyfect as fx
from pyfect import effect
from pyfect.deferred import Deferred
from pyfect.duration import millis
from pyfect.exit import Exit
from pyfect.http import hypercorn_server, live_server, router, server_response, uvicorn_server
from pyfect.http.asgi import AsgiWebSocket, Message
from pyfect.http.server import HttpServer
from pyfect.http.server_request import HttpServerRequest
from pyfect.net.net_address import InetAddressV4
from pyfect.queue import Queue
from pyfect.scope import Scope, acquire_release, scoped
from pyfect.socket import CloseEvent, SocketCloseError, SocketError, SocketService
from pyfect.socket.server import make_web_socket

CLOSE_FRAME = b"\x88\x05\x0f\xa0bye"
SHORT = "500 millis"


def _silent(port: int) -> socket.socket:
    """A client that opens a WebSocket and then answers nothing."""
    conn = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    conn.sendall(
        f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
        f"Sec-WebSocket-Key: {key}\r\n\r\n".encode()
    )
    head = b""
    while not head.endswith(b"\r\n\r\n"):
        head += conn.recv(1)
    return conn


def _answering(port: int) -> ClientConnection:
    return connect(f"ws://127.0.0.1:{port}/ws")


def _connected(port: int) -> fx.Effect[socket.socket, Any, Scope]:
    """A silent client, open until the scope closes."""
    opened = effect.blocking(lambda: _silent(port))
    return acquire_release(opened, lambda conn, _: effect.sync(conn.close))


def _serve(
    handle: Callable[[SocketService], fx.Effect[Any, Any, Any]],
    program: Callable[[int], fx.Effect[Any, Any, Any]],
    server: Any = live_server,
    **options: Any,
) -> Any:
    @fx.fn
    def upgraded():
        request = yield from HttpServerRequest()
        sock = yield from request.upgrade
        yield from scoped(handle(sock))
        return server_response.empty()

    @fx.fn
    def run():
        address = (yield from HttpServer()).address
        assert isinstance(address, InetAddressV4)
        return (yield from scoped(program(address.port)))

    routes: fx.Layer[Any, Any, Any] = router.add("GET", "/ws", upgraded())
    served = run().pipe(fx.provide(router.serve(routes, disable_logger=True)))
    listening: fx.Layer[Any, Any] = server.layer_test(**options)
    return fx.run_blocking(scoped(served).pipe(fx.provide(listening)).or_die())


@fx.fn
def _close_then_read(sock: SocketService):
    reader = yield from sock.reader
    writer = yield from sock.writer
    yield from writer.write(CloseEvent(4000, "bye"))
    while True:
        yield from reader.pull


@pytest.mark.parametrize(
    ("client", "timeout"),
    [
        pytest.param(_answering, "10 seconds", id="responsive-10s"),
        pytest.param(_silent, "250 millis", id="unresponsive-250ms"),
        # Only the close timeout can end this shutdown before the graceful timeout.
        pytest.param(_silent, "1 hour", id="unresponsive-1h"),
    ],
)
def test_shuts_down_web_sockets(client: Callable[[int], Any], timeout: str) -> None:
    """shuts down $peer WebSockets ($timeout)

    A shutdown that waits for the peer trips the per-test alarm."""

    @fx.fn
    def read(sock: SocketService):
        reader = yield from sock.reader
        while True:
            yield from reader.pull

    @fx.fn
    def program(port: int):
        held.enter_context((yield from effect.blocking(lambda: client(port))))

    with ExitStack() as held:
        _serve(read, program, graceful_shutdown_timeout=timeout, websocket_close_timeout=SHORT)


@pytest.mark.parametrize(
    ("server", "options"),
    [
        (live_server, {"websocket_close_timeout": SHORT}),
        (hypercorn_server, {"websocket_close_timeout": SHORT}),
        # Reports the close as soon as it has sent it.
        (uvicorn_server, {}),
    ],
    ids=["live", "hypercorn", "uvicorn"],
)
def test_a_handler_that_closed_is_not_left_reading_a_silent_peer(
    server: Any, options: dict[str, Any]
) -> None:
    ended: Deferred[Exit[Any, Any]] = Deferred()

    @fx.fn
    def program(port: int):
        client = yield from _connected(port)
        yield from ended.wait().timeout("5 seconds")
        return (yield from effect.blocking(lambda: client.recv(64)))

    def handle(sock: SocketService) -> fx.Effect[Any, Any, Any]:
        return scoped(_close_then_read(sock)).on_exit(ended.succeed)

    assert _serve(handle, program, server, **options) == CLOSE_FRAME


@pytest.mark.parametrize("server", [live_server, hypercorn_server])
@pytest.mark.parametrize(
    "options", [{}, {"websocket_close_timeout": "1 hour"}], ids=["default", "1h"]
)
def test_a_slow_peer_has_until_the_close_timeout(server: Any, options: dict[str, Any]) -> None:
    """By default more than Effect's 500 ms, in which a slow link may not deliver what was sent
    before the close."""
    ended: Deferred[None] = Deferred()

    @fx.fn
    def program(port: int):
        yield from _connected(port)
        return (yield from ended.wait().timeout_option("1 second"))

    def handle(sock: SocketService) -> fx.Effect[Any, Any, Any]:
        return scoped(_close_then_read(sock)).on_exit(lambda _: ended.succeed(None))

    assert _serve(handle, program, server, **options) is None


def test_a_peer_that_stopped_reading_is_dropped_once_the_handler_is_done() -> None:
    """The bytes it never takes used to hold the connection, which the server no longer
    tracks once the handler is done."""
    done: Deferred[None] = Deferred()

    @fx.fn
    def flood(sock: SocketService):
        yield from sock.reader
        writer = yield from sock.writer
        yield from writer.write(b"x" * (32 * 1024 * 1024)).timeout_option("100 millis")

    def dropped(client: socket.socket) -> None:
        client.settimeout(0.2)

        def refused() -> bool:
            try:
                client.sendall(b"\0" * 4096)
            except TimeoutError:
                return False
            except OSError:
                return True
            return False

        wait_until(refused, what="the server to drop a client that stopped reading", poll=0.05)

    @fx.fn
    def program(port: int):
        client = yield from _connected(port)
        yield from done.wait().timeout("5 seconds")
        yield from effect.blocking(lambda: dropped(client))

    _serve(
        lambda sock: scoped(flood(sock)).ensuring(done.succeed(None)),
        program,
        websocket_close_timeout=SHORT,
    )


def test_releases_a_web_socket_that_does_not_answer_the_close_frame() -> None:
    """releases a WebSocket that does not answer the close frame"""

    @fx.fn
    def program():
        server = yield from make_web_socket(0, "127.0.0.1", close_timeout=0.5)
        assert isinstance(server.address, InetAddressV4)
        port = server.address.port
        ended = yield from Queue[SocketError, Any].unbounded()

        def handle(sock: SocketService) -> fx.Effect[Any, Any, Any]:
            return scoped(_close_then_read(sock)).catch_all(ended.offer)

        yield from server.run(handle).fork_scoped()
        yield from _connected(port)
        return (yield from ended.take().timeout("5 seconds"))

    error = fx.run_blocking(scoped(program()).or_die())
    assert isinstance(error.reason, SocketCloseError)
    assert error.reason.code == 1006


def test_an_asgi_web_socket_finishes_when_the_server_cannot_send_its_close() -> None:
    """A peer that stopped reading holds the ASGI server's ``send``, so neither the close
    nor a disconnect ever comes."""
    closes: list[int | None] = []

    async def main() -> None:
        stuck = asyncio.Event()

        async def send(message: Message) -> None:
            if message["type"] != "websocket.accept":
                await stuck.wait()

        async def receive() -> Message:
            await stuck.wait()
            raise AssertionError("nothing arrives")

        ws = AsgiWebSocket(receive, send, close_timeout=millis(100))
        ws.add_event_listener("close", lambda event: closes.append(event.code))
        await ws.accept(None)
        ws.send("never read")
        await asyncio.wait_for(ws.finish(), 5)

    asyncio.run(main())
    assert closes == [1006]
