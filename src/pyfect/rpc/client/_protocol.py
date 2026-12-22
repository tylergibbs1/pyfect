"""The transport of an RPC client (Effect's ``RpcClient.Protocol``)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Never, Self

from pyfect._context_effects import service_option
from pyfect._core import Effect
from pyfect._released import closed_message
from pyfect._service_copy import replaced
from pyfect.context import Context, Tag
from pyfect.effect import context, fail, gen, never, provide_context, succeed, suspend
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc._receiver import Receiver
from pyfect.rpc.client_error import RpcClientDefect, RpcClientError
from pyfect.rpc.message import (
    ClientProtocolError,
    MalformedMessage,
    RequestId,
    ServerMessage,
    decode_from_server,
)
from pyfect.rpc.serialization import CodecFor, Frame
from pyfect.scope import Scope
from pyfect.workers.worker import Transfers

_VOID: Effect[None] = succeed(None)

type Message = Mapping[str, Any]
type WriteResponse = Callable[[Message], Effect[None]]
type Send = Callable[[int, Message], Effect[None, RpcClientError]]
type SendTransferring = Callable[[int, Message, Transfers], Effect[None, RpcClientError]]
"""A send that also takes the values to move with the message (a worker's
transfer list)."""


class ClientProtocolService:
    """A client transport (Effect's ``RpcClient.Protocol``): ``run``
    delivers the responses for a client, ``send`` writes its messages.
    ``with_run_client`` builds one from its parts. A transport given
    ``send_transferring`` supports transferables (Effect's
    ``supportsTransferables``): each request is encoded with a ``Collector``
    of its own, and sent with what it collected."""

    __slots__ = ("_codec_for", "_run", "_send", "_send_transferring", "supports_ack")

    supports_ack: bool
    """Whether the server expects an ``Ack`` after each stream chunk."""

    def __replace__(self, **changes: Any) -> Self:
        """A copy with ``changes`` to the constructor's arguments (``copy.replace``)."""
        return replaced(self, changes)

    def __init__(
        self,
        run: Callable[[int, WriteResponse], Effect[Never]],
        send: Send,
        supports_ack: bool,
        codec_for: CodecFor,
        *,
        send_transferring: SendTransferring | None = None,
    ) -> None:
        self._run = run
        self._send = send
        self.supports_ack = supports_ack
        self._codec_for = codec_for
        self._send_transferring = send_transferring

    @property
    def supports_transferables(self) -> bool:
        """Whether ``send`` passes on the values to move with a message."""
        return self._send_transferring is not None

    def run(self, client_id: int, f: WriteResponse) -> Effect[Never]:
        """Hands each encoded response for ``client_id`` to ``f``, until
        interrupted (it never returns and never fails)."""
        return self._run(client_id, f)

    def send(
        self, client_id: int, message: Message, transfers: Transfers = ()
    ) -> Effect[None, RpcClientError]:
        """Writes the encoded ``message`` of ``client_id``, moving
        ``transfers`` with it when the transport supports transferables (the
        others ignore them); fails with ``RpcClientError`` when the
        transport cannot write it (and, for a protocol from
        ``with_run_client``, once its scope has closed)."""
        if self._send_transferring is not None:
            return self._send_transferring(client_id, message, transfers)
        return self._send(client_id, message)

    @property
    def codec_for(self) -> CodecFor:
        """``codec_for(schema)``: the codec filling the value holes of the
        messages for ``schema``, the very function of the
        ``RpcSerialization`` behind this transport (encode caches compare
        it by identity)."""
        return self._codec_for


class ClientProtocol(Tag[ClientProtocolService], key="effect/rpc/RpcClient/Protocol"):
    """The transport of the clients made in the context."""


@dataclass(frozen=True, slots=True)
class ClientProtocolParts:
    """A client protocol without its ``run`` (see ``with_run_client``)."""

    send: Send
    supports_ack: bool
    codec_for: CodecFor
    send_transferring: SendTransferring | None = None


type WriteTo = Callable[[int, Message], Effect[None]]


def with_run_client[EX, RX](
    make: Callable[[WriteTo, set[int]], Effect[ClientProtocolParts, EX, RX]],
) -> Effect[ClientProtocolService, EX, RX]:
    """A client protocol from its parts, made with the function writing a
    response to a client and the set of running clients (Effect's
    ``Utils.withRunClient``). Responses for a client that sent a request
    but is not running yet are kept until it runs; responses for any other
    client (one that stopped running) are dropped, so nothing is kept for
    a client that never runs again (Effect keeps them).

    When the ``Scope`` the protocol is made in closes, the calls waiting
    and every later call fail with an ``RpcClientError`` saying the
    protocol is closed (in Effect they wait forever): a client made with
    ``make(Group).pipe(provide(protocol))`` outlives its protocol.

    Each run of the effect makes its own state, so a layer over it
    serves every run it is provided to."""

    def per_run() -> Effect[ClientProtocolService, EX, RX]:
        client_ids: set[int] = set()
        buffers: dict[int, list[tuple[Message, Context[Any]]]] = {}
        writes: dict[int, WriteResponse] = {}
        awaited: set[int] = set()
        """The clients that sent a request and have not stopped running."""
        released: list[RpcClientError] = []

        def write(client_id: int, response: Message) -> Effect[None]:
            def body() -> Effect[None]:
                found = writes.get(client_id)
                if found is not None:
                    return found(response)
                if client_id not in awaited:
                    return _VOID

                def keep(services: Context[Any]) -> None:
                    buffers.setdefault(client_id, []).append((response, services))

                return context().map(keep)

            return suspend(body)

        def build(parts: ClientProtocolParts) -> ClientProtocolService:
            transferring = parts.send_transferring

            def send_with(
                client_id: int, message: Message, transfers: Transfers
            ) -> Effect[None, RpcClientError]:
                def body() -> Effect[None, RpcClientError]:
                    if released:
                        return fail(released[0])
                    if message.get("_tag") == "Request":
                        awaited.add(client_id)
                    if transferring is not None:
                        return transferring(client_id, message, transfers)
                    return parts.send(client_id, message)

                return suspend(body)

            def send(client_id: int, message: Message) -> Effect[None, RpcClientError]:
                return send_with(client_id, message, ())

            def run(client_id: int, f: WriteResponse) -> Effect[Never]:
                @gen
                def running():
                    client_ids.add(client_id)
                    writes[client_id] = f
                    for response, services in buffers.pop(client_id, []):
                        yield from suspend(lambda r=response: f(r)).pipe(provide_context(services))

                    def leave(_: object) -> Effect[None]:
                        client_ids.discard(client_id)
                        awaited.discard(client_id)
                        writes.pop(client_id, None)
                        buffers.pop(client_id, None)
                        return _VOID

                    return (yield from never.on_exit(leave))

                return running

            return ClientProtocolService(
                run,
                send,
                parts.supports_ack,
                parts.codec_for,
                send_transferring=None if transferring is None else send_with,
            )

        def release(_: object) -> Effect[None]:
            error = protocol_closed()
            released.append(error)
            failure: Message = {"_tag": "ClientProtocolError", "error": error}

            @gen
            def fail_waiting():
                for f in list(writes.values()):
                    yield from f(failure)

            return fail_waiting.uninterruptible()

        @gen
        def made():
            service = yield from make(write, client_ids).map(build)
            scope = yield from service_option(Scope)
            if scope is not None:
                # Added last, so it runs first: the waiting calls fail before
                # the transport is torn down.
                yield from scope.value.add_finalizer(release)
            return service

        return made

    return suspend(per_run)


def receive_from_server(
    receiver: Receiver, data: Frame
) -> list[ServerMessage | TooLarge | Undecodable]:
    """The messages of a server in ``data``, and what of it could not be read in its place."""
    messages: list[ServerMessage | TooLarge | Undecodable] = []
    for item in receiver.receive(data):
        if isinstance(item, (TooLarge, Undecodable)):
            messages.append(item)
            continue
        try:
            messages.extend(decode_from_server((item,)))
        except MalformedMessage as error:
            messages.append(Undecodable(error, is_last=False))
    return messages


def request_failed(request_id: RequestId, error: RpcClientError) -> ClientProtocolError:
    """The response that fails one request, and leaves the client's others."""
    return {"_tag": "ClientProtocolError", "error": error, "requestIds": [request_id]}


def discard_ack(request_id: object) -> Message:
    """The exit that finishes a discarded call whose peer answers nothing (a JSON-RPC
    notification to a peer without control messages)."""
    return {"_tag": "Exit", "requestId": request_id, "exit": {"_tag": "Success", "value": None}}


def protocol_closed() -> RpcClientError:
    """The error of a call through a client protocol whose scope closed."""
    return RpcClientError(
        reason=RpcClientDefect(
            message=closed_message("RPC client protocol")
            + ": provide the protocol around the code that uses the client,"
            " or pass it as make(Group, layer=protocol)"
        )
    )


__all__ = [
    "ClientProtocol",
    "ClientProtocolParts",
    "ClientProtocolService",
    "Message",
    "Send",
    "SendTransferring",
    "WriteResponse",
    "WriteTo",
    "discard_ack",
    "protocol_closed",
    "receive_from_server",
    "request_failed",
    "with_run_client",
]
