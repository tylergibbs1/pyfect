"""The socket transport of an RPC client (Effect's ``makeProtocolSocket``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Never, Self, cast

from pyfect import schedule
from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect._service_copy import replaced
from pyfect.cause import Cause
from pyfect.clock import Clock
from pyfect.context import Reference
from pyfect.duration import Duration, from_input_unsafe, nanos_or_infinite
from pyfect.duration import Input as DurationInput
from pyfect.effect import fail, gen, succeed, suspend
from pyfect.latch import Latch
from pyfect.logger import log_error
from pyfect.result import Ok
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc._receiver import Receiver
from pyfect.rpc.client._protocol import (
    ClientProtocolParts,
    ClientProtocolService,
    Message,
    WriteTo,
    discard_ack,
    receive_from_server,
    request_failed,
    with_run_client,
)
from pyfect.rpc.client_error import RpcClientDefect, RpcClientError
from pyfect.rpc.message import PING, ServerMessage
from pyfect.rpc.serialization import (
    Frame,
    MaxBufferSizeExceeded,
    RpcSerialization,
    RpcSerializationService,
)
from pyfect.schedule import Schedule
from pyfect.scope import Scope, fork_scoped, scoped
from pyfect.socket import (
    CloseEvent,
    Socket,
    SocketError,
    SocketOpenError,
    SocketReadError,
    SocketService,
    Writer,
)
from pyfect.socket import SocketError as SocketErrorClass

_VOID: Effect[None] = succeed(None)


def _key(request_id: object) -> tuple[type[object], object]:
    """A request id as a dict key: ``1`` and ``"1"`` stay apart."""
    return (type(request_id), request_id)


def _defect(message: str, cause: object) -> RpcClientError:
    return RpcClientError(reason=RpcClientDefect(message=message, cause=cause))


class ConnectionHooksService:
    """Effects a socket protocol runs when it connects and when it
    disconnects (Effect's ``RpcClient.ConnectionHooks``)."""

    __slots__ = ("_on_connect", "_on_disconnect")

    def __replace__(self, **changes: Any) -> Self:
        """A copy with ``changes`` to the constructor's arguments (``copy.replace``)."""
        return replaced(self, changes)

    def __init__(self, on_connect: Effect[None], on_disconnect: Effect[None]) -> None:
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect

    @property
    def on_connect(self) -> Effect[None]:
        """Run each time the socket connects (its reader opened), before
        any message is read; it never fails."""
        return self._on_connect

    @property
    def on_disconnect(self) -> Effect[None]:
        """Run each time a connection attempt ends (the socket failed or a
        ping timed out), whether or not it had connected; it never fails."""
        return self._on_disconnect


class ConnectionHooks(
    Reference[ConnectionHooksService | None], key="effect/rpc/RpcClient/ConnectionHooks"
):
    """The ``ConnectionHooks`` of the socket protocols made here."""

    @classmethod
    def default(cls) -> ConnectionHooksService | None:
        return None


def default_retry_policy() -> Schedule[Any, Any, Never, Never]:
    """Exponential from 0.5s by 1.5, at most 5s apart."""
    return cast(
        "Schedule[Any, Any, Never, Never]",
        schedule.min(schedule.exponential("500 millis", 1.5), schedule.spaced("5 seconds")),
    )


class _Pinger:
    """Ticks from when the protocol is made (a socket that never opens is dropped as silent)
    and again from the first open, so a connection is silent no sooner than two intervals
    after it opened. Reconnects leave the ticks where they are, so clients made together are
    declared silent together however long each takes to reconnect."""

    __slots__ = (
        "_awaiting",
        "_clock",
        "_first_open",
        "_last_seen",
        "_open",
        "_ping",
        "_timeout",
        "latch",
    )

    def __init__(self, clock: Any, timeout: Duration) -> None:
        self._clock = clock
        self._timeout = nanos_or_infinite(timeout)
        self._last_seen = clock.monotonic_nanos_unsafe()
        self._awaiting = False
        self._open = False
        self._ping: Fiber[None, Never] | None = None
        """The last ping's write."""
        self._first_open = Latch(False)
        self.latch = Latch(False)

    def opened(self) -> Effect[None]:
        """The connection opened: the silence counts from now, and the ticks too if it is
        the first open."""

        def restart() -> Effect[None]:
            self.on_frame()
            self._open = True
            return self._first_open.open().as_void()

        return suspend(restart)

    def ticking(self, ticks: Effect[Never, Any]) -> Effect[Never, Any]:
        """``ticks``, started again at the first open only."""
        return ticks.race_first(self._first_open.wait()).and_then(ticks)

    def on_frame(self) -> None:
        self._last_seen = self._clock.monotonic_nanos_unsafe()
        self._awaiting = False

    def reset(self) -> Effect[None]:
        """A new connection attempt: a ping still being written to the last one ends."""

        def restart() -> Effect[None]:
            self.on_frame()
            self._open = False
            self.latch.close_unsafe()
            ping, self._ping = self._ping, None
            return _VOID if ping is None else ping.interrupt()

        return suspend(restart)

    def tick(self, write_ping: Effect[None, Any]) -> Effect[None]:
        def written(ping: Fiber[None, Never]) -> None:
            self._ping = ping

        def body() -> Effect[None]:
            writing = self._ping is not None and self._ping.poll_unsafe() is None
            elapsed = self._clock.monotonic_nanos_unsafe() - self._last_seen
            # A write still waiting for the socket to open is not silence.
            if self._awaiting and (self._open or not writing) and elapsed > self._timeout:
                return self.latch.open().as_void()
            self._awaiting = True
            if writing:
                return _VOID
            # Forked, as a stalled peer can block the write and must still time out.
            return write_ping.ignore().fork(start_immediately=True).map(written)

        return suspend(body)


@dataclass(frozen=True, slots=True)
class SocketOptions:
    """How a socket protocol keeps its connection: a ping every
    ``ping_interval`` (dropping the connection when nothing came back
    within ``ping_timeout``), reconnecting by ``retry_policy``.
    ``retry_transient_errors`` keeps requests waiting while the socket
    cannot open (reporting each error to ``on_transient_error``)."""

    ping_interval: DurationInput = "5 seconds"
    ping_timeout: DurationInput | None = None
    retry_transient_errors: bool = False
    retry_policy: Schedule[Any, Any, Never, Never] | None = None
    on_transient_error: Callable[[RpcClientError], Effect[None]] | None = None
    on_ping_timeout: Effect[None] | None = None


def _client_error(error: SocketError) -> RpcClientError:
    return RpcClientError(reason=error.reason)


class _SocketClient:
    __slots__ = (
        "_current_error",
        "_ids",
        "_options",
        "_parser",
        "_pinger",
        "_requests",
        "_serialization",
        "_write",
        "_writer",
    )

    def __init__(
        self,
        serialization: RpcSerializationService,
        *,
        write: WriteTo,
        ids: set[int],
        writer: Writer,
        pinger: _Pinger,
        options: SocketOptions,
    ) -> None:
        self._serialization = serialization
        self._write = write
        self._ids = ids
        self._writer = writer
        self._pinger = pinger
        self._options = options
        self._parser = Receiver(serialization)
        self._requests: dict[object, int] = {}
        self._current_error: RpcClientError | None = None

    def write_ping(self) -> Effect[None, RpcClientError]:
        return suspend(lambda: self._write_frame(self._parser.encode(PING)))

    def _write_frame(self, frame: Frame | None) -> Effect[None, RpcClientError]:
        """A failed write is the client's error, its socket reason kept."""
        if frame is None:
            return _VOID
        return self._writer.write(frame).map_error(_client_error)

    def _broadcast(self, response: Message) -> Effect[None]:
        @gen
        def deliver():
            for client_id in list(self._ids):
                yield from self._write(client_id, response)

        if response.get("_tag") not in ("Defect", "ClientProtocolError"):
            return deliver
        self._requests.clear()
        return deliver.uninterruptible()

    def broadcast_error(self, error: RpcClientError) -> Effect[None]:
        self._current_error = error
        return self._broadcast({"_tag": "ClientProtocolError", "error": error})

    def _process(self, data: Frame) -> Effect[None, SocketError]:
        received = receive_from_server(self._parser, data)
        if not received:
            return _VOID
        if not isinstance(received[0], Undecodable):
            self._pinger.on_frame()

        @gen
        def each():
            for response in received:
                match response:
                    case Undecodable():
                        yield from self._undecodable(response)
                    case TooLarge():
                        yield from self._too_large(response)
                    case _:
                        yield from self._route(response)

        return each

    def _undecodable(self, data: Undecodable) -> Effect[None, SocketError]:
        """Nobody knows whose response it was, so every request fails. The connection goes on
        unless nothing more can be read from it: then it is made again."""
        error = data.error
        failed = self._broadcast(
            {"_tag": "ClientProtocolError", "error": _defect("Error decoding message", error)}
        )
        if not data.is_last:
            return failed
        close = (
            self._writer.write(CloseEvent(1009, str(error))).ignore()
            if isinstance(error, MaxBufferSizeExceeded)
            else _VOID
        )
        reconnect = fail(SocketErrorClass(reason=SocketReadError(cause=error)))
        logged = log_error("Error decoding RPC message", error).annotate_logs(
            {"module": "RpcClient"}
        )
        return failed.and_then(logged).and_then(close).and_then(reconnect)

    def _too_large(self, response: TooLarge) -> Effect[None]:
        """Only the request it answers fails. The server is told to stop a stream, whose chunk
        nobody will acknowledge."""
        request_id = response.request_id
        client_id = self._requests.pop(_key(request_id), None)
        if client_id is None:
            return _VOID
        error = _defect("Error decoding message", response.error)
        failed = self._write(client_id, request_failed(request_id, error))
        if response.tag == "Exit":
            return failed
        interrupt = {"_tag": "Interrupt", "requestId": request_id}
        return failed.and_then(self._write_frame(self._parser.encode(interrupt)).ignore())

    def _route(self, response: ServerMessage) -> Effect[None]:
        if response["_tag"] == "Pong":
            return _VOID
        if response["_tag"] == "Defect":
            return self._broadcast(response)
        key = _key(response["requestId"])
        client_id = self._requests.get(key)
        if client_id is None:
            return self._broadcast(response)
        if response["_tag"] == "Exit":
            self._requests.pop(key, None)
        return self._write(client_id, response)

    def connection(
        self, socket: SocketService, hooks: ConnectionHooksService | None
    ) -> Effect[Never, SocketError, Any]:
        """One connection: read until the socket fails or a ping times out.
        ``hooks`` run when it connects, and when it ends, connected or not."""

        def body() -> Effect[Never, SocketError, Any]:
            self._parser = Receiver(self._serialization)
            connected: list[bool] = []

            @gen
            def read():
                reader = yield from socket.reader
                self._current_error = None
                connected.append(True)
                yield from self._pinger.opened()
                if hooks is not None:
                    yield from hooks.on_connect
                while True:
                    frames = yield from reader.pull
                    for frame in frames:
                        yield from self._process(frame)

            on_timeout = self._options.on_ping_timeout or _VOID

            @gen
            def timed_out():
                yield from scoped(read).race_first(self._pinger.latch.wait())
                if connected:
                    yield from on_timeout.ignore_cause()
                return (
                    yield from fail(
                        SocketErrorClass(reason=SocketReadError(cause=RuntimeError("ping timeout")))
                    )
                )

            return self._pinger.reset().and_then(timed_out)

        connection = suspend(body)
        return connection if hooks is None else connection.ensuring(hooks.on_disconnect)

    def on_cause(self, cause: Cause[SocketError]) -> Effect[None]:
        """Tell the clients how the connection ended: its socket error, or
        an ``RpcClientDefect`` for a defect or an interruption."""
        found = cause.find_error()
        if not isinstance(found, Ok):
            defect = _defect("Unknown socket error", cause.squash())
            return self.broadcast_error(defect)
        error = found.value
        rpc_error = _client_error(error)
        if self._options.retry_transient_errors and isinstance(error.reason, SocketOpenError):
            hook = self._options.on_transient_error
            return _VOID if hook is None else hook(rpc_error).ignore_cause()
        return self.broadcast_error(rpc_error)

    def send(self, client_id: int, message: Message) -> Effect[None, RpcClientError]:
        def body() -> Effect[None, RpcClientError]:
            if self._current_error is not None:
                return fail(self._current_error)
            tag = message.get("_tag")
            if tag == "Interrupt":
                request_id = message["requestId"]
                self._requests.pop(_key(request_id), None)
            written = suspend(lambda: self._write_frame(self._parser.encode(message)))
            if tag != "Request":
                return written
            if message.get("discard") and not self._serialization.supports_control_messages:
                # A plain JSON-RPC peer sends nothing back for a notification.
                return written.and_then(self._write(client_id, discard_ack(message["id"])))
            key = _key(message["id"])
            self._requests[key] = client_id
            return written.on_error(lambda _: succeed(self._requests.pop(key, None)).as_void())

        return suspend(body)


def make_protocol_socket(
    options: SocketOptions | None = None,
) -> Effect[ClientProtocolService, Never, Scope | RpcSerialization | Socket]:
    """A client protocol over the ``Socket`` in the context, reconnecting
    when it drops."""
    resolved = options or SocketOptions()

    def parts(write: WriteTo, ids: set[int]) -> Effect[ClientProtocolParts, Never, Any]:
        @gen
        def make():
            socket = yield from Socket()
            serialization = yield from RpcSerialization()
            hooks = yield from ConnectionHooks()
            clock = yield from Clock()
            writer = yield from socket.writer
            interval = from_input_unsafe(resolved.ping_interval)
            timeout = (
                interval
                if resolved.ping_timeout is None
                else from_input_unsafe(resolved.ping_timeout)
            )
            pinger = _Pinger(clock, timeout)
            client = _SocketClient(
                serialization, write=write, ids=ids, writer=writer, pinger=pinger, options=resolved
            )
            # A peer without control messages answers no ping, so none is sent.
            if serialization.supports_control_messages:
                ticks = pinger.tick(client.write_ping()).delay(interval).forever()
                yield from fork_scoped(pinger.ticking(ticks).interruptible())
            policy = resolved.retry_policy or default_retry_policy()
            connection = client.connection(socket, hooks).tap_cause(client.on_cause)
            yield from fork_scoped(
                connection.retry(policy).catch_all(
                    lambda error: client.broadcast_error(RpcClientError(reason=error.reason))
                )
            )
            return ClientProtocolParts(client.send, True, serialization.codec_for)

        return make

    return cast(
        "Effect[ClientProtocolService, Never, Scope | RpcSerialization | Socket]",
        with_run_client(parts),
    )


__all__ = [
    "ConnectionHooks",
    "ConnectionHooksService",
    "SocketOptions",
    "default_retry_policy",
    "make_protocol_socket",
]
