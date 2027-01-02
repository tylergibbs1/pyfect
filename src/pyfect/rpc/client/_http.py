"""The HTTP transport of an RPC client (Effect's ``makeProtocolHttp``):
each request is POSTed, alone or in a batch with the requests made with
it, and the response body holds the responses."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Never, cast

from pyfect import exit as Exit
from pyfect._core import Effect
from pyfect.clock import sleep
from pyfect.deferred import Deferred
from pyfect.duration import Input as DurationInput
from pyfect.effect import fail, gen, succeed, suspend
from pyfect.http import body as http_body
from pyfect.http.client import HttpClientService
from pyfect.http.error import HttpClientError, HttpClientErrorSchema
from pyfect.http.response import filter_status_ok
from pyfect.latch import Latch
from pyfect.rpc._defects import refusal_for
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc._receiver import Receiver
from pyfect.rpc.client._protocol import (
    ClientProtocolParts,
    ClientProtocolService,
    Message,
    WriteResponse,
    WriteTo,
    discard_ack,
    receive_from_server,
    request_failed,
    with_run_client,
)
from pyfect.rpc.client_error import RpcClientDefect, RpcClientError
from pyfect.rpc.message import ServerMessage
from pyfect.rpc.serialization import (
    Frame,
    MaxBufferSizeExceeded,
    RpcSerialization,
    RpcSerializationService,
)
from pyfect.scope import CloseableScope, fork_in, scoped
from pyfect.tracer import DisablePropagation, ExternalSpan, SpanLink

_VOID: Effect[None] = succeed(None)

type _Pending = set[str] | None
"""The ids of an exchange's requests left without an exit, or ``None``
when the server sent no response at all."""


@dataclass(frozen=True, slots=True)
class Batch:
    """Send the requests a client makes within ``window`` of the first in
    one HTTP request, or as soon as there are ``max_size`` of them."""

    window: DurationInput
    max_size: int | None = None


def _defect(message: str, cause: object) -> RpcClientError:
    return RpcClientError(reason=RpcClientDefect(message=message, cause=cause))


def _http_error(error: object) -> RpcClientError:
    if isinstance(error, RpcClientError):
        return error
    if isinstance(error, HttpClientError):
        return RpcClientError(reason=HttpClientErrorSchema.from_http_client_error(error))
    return _defect("HTTP request failed", error)


class _HttpExchange:
    """Sends requests in one HTTP request, writing each response as it is
    decoded."""

    __slots__ = ("_client", "_refusal", "_serialization", "_write")

    def __init__(
        self,
        client: HttpClientService[Any, Any],
        serialization: RpcSerializationService,
        write: WriteTo,
    ) -> None:
        self._client = client
        self._refusal = refusal_for(serialization.codec_for)
        self._serialization = serialization
        self._write = write

    def is_notification(self, request: Message) -> bool:
        """A discarded call to a peer without control messages: a JSON-RPC notification, which
        gets no reply, so it ends once the server accepts the HTTP request."""
        return bool(request.get("discard")) and not self._serialization.supports_control_messages

    def acknowledge(self, client_id: int, request: Message) -> Effect[None]:
        return self._write(client_id, discard_ack(request["id"]))

    def send(
        self,
        client_id: int,
        requests: list[Message],
        accepted: Deferred[None, RpcClientError] | None = None,
    ) -> Effect[_Pending, RpcClientError]:
        """POST ``requests`` and write the responses. ``accepted`` is completed by the
        response's status: with nothing for a 2xx, else with the status error."""
        serialization = self._serialization
        parser = Receiver(serialization)
        pending = {str(request["id"]) for request in requests}
        seen: list[bool] = []
        cut_off: list[bool] = []

        def on_response(response: ServerMessage) -> Effect[None]:
            seen.append(True)
            if response["_tag"] == "Exit":
                pending.discard(str(response["requestId"]))
            elif response["_tag"] == "Defect":
                # A defect ends every request of the client.
                pending.clear()
            return self._write(client_id, response)

        def on_refused(answer: Message) -> Effect[None]:
            """This side's own limit answers a request, as the server's would."""
            return on_response(cast("ServerMessage", answer))

        def on_too_large(response: TooLarge) -> Effect[None]:
            """Only the call it answers fails."""
            seen.append(True)
            pending.discard(str(response.request_id))
            if response.tag != "Exit":
                cut_off.append(True)
            error = _defect("Error decoding HTTP response", response.error)
            return self._write(client_id, request_failed(response.request_id, error))

        def each(frame: Frame) -> Effect[bool, RpcClientError]:
            """Whether to read on: with no call left to answer, closing the response stops the
            streams on the server that a response too large to read cut off here."""

            @gen
            def run():
                for response in receive_from_server(parser, frame):
                    match response:
                        case TooLarge():
                            yield from on_too_large(response)
                        case Undecodable(error=error):
                            yield from fail(_defect("Error decoding HTTP response", error))
                        case _:
                            yield from on_response(response)
                return bool(pending) or not cut_off

            return run

        @gen
        def exchange():
            sent, encoded, refused = _encode(parser, requests)
            for request in refused:
                yield from self._refusal(request).flat_map(on_refused)
            if not sent:
                return pending
            content_type = serialization.content_type
            body = (
                http_body.text(encoded, content_type)
                if isinstance(encoded, str)
                else http_body.bytes_(encoded or b"", content_type)
            )
            if all(self.is_notification(request) for request in sent):
                # Finish on the status; closing the scope releases the unread body.
                yield from scoped(
                    self._client.with_scope().post("", body=body).flat_map(filter_status_ok)
                ).map_error(_http_error)
                return set[str]()
            response = yield from self._client.post("", body=body).map_error(_http_error)
            if accepted is not None:
                status = filter_status_ok(response).map_error(_http_error).as_void()
                yield from accepted.complete(status)
            if not serialization.includes_framing:
                data = yield from response.text.map_error(_http_error)
                yield from each(data)
            else:
                yield from response.stream.map_error(_http_error).run_for_each_while(each)
            return pending if seen else None

        return exchange


def _encode(
    parser: Receiver, requests: list[Message]
) -> tuple[list[Message], Frame | None, list[TooLarge]]:
    """The requests to send, their encoding, and the ones too large to send: only those fail."""
    try:
        return requests, _encode_all(parser, requests), []
    except MaxBufferSizeExceeded:
        sent: list[Message] = []
        refused: list[TooLarge] = []
        for request in requests:
            try:
                parser.encode(request)
            except MaxBufferSizeExceeded as error:
                refused.append(TooLarge("Request", request["id"], error))
            else:
                sent.append(request)
        return sent, _encode_all(parser, sent) if sent else None, refused


def _encode_all(parser: Receiver, requests: list[Message]) -> Frame | None:
    return parser.encode(requests[0] if len(requests) == 1 else requests)


def _in_batch_span[A, E, R](sent: Effect[A, E, R], requests: Sequence[Message]) -> Effect[A, E, R]:
    """In a root span with a link to the span of each call, as none of them is its parent."""
    callers: dict[str, ExternalSpan] = {}
    for request in requests:
        trace_id, span_id = request.get("traceId"), request.get("spanId")
        if trace_id is not None and span_id is not None and span_id not in callers:
            callers[span_id] = ExternalSpan(span_id, trace_id, request.get("sampled") is not False)
    if not callers:
        return sent
    return (
        sent.with_span(
            "RpcClient.batch",
            root=True,
            sampled=any(span.sampled for span in callers.values()),
            links=[SpanLink(span) for span in callers.values()],
            attributes={"batchSize": len(requests)},
            capture_stack_trace=False,
        )
        # The batch runs in the context of the call that opened it, which has no say over the
        # tracing of the others.
        .update_service(DisablePropagation, lambda _: False)
        .with_tracer_enabled(True)
    )


def _request_exit(request: Message, pending: _Pending) -> Effect[None, RpcClientError]:
    """How one request of an exchange ends, from what the exchange left."""
    if pending is None:
        return fail(_defect("Received empty HTTP response from RPC server", request))
    if str(request["id"]) in pending:
        return fail(_defect("HTTP response ended before RPC request completed", request))
    return _VOID


def _unbatched(
    exchange: _HttpExchange,
) -> Callable[[int, Message], Effect[None, RpcClientError]]:
    def send(client_id: int, request: Message) -> Effect[None, RpcClientError]:
        return exchange.send(client_id, [request]).flat_map(
            lambda pending: (
                exchange.acknowledge(client_id, request)
                if exchange.is_notification(request)
                else _request_exit(request, pending)
            )
        )

    return send


@dataclass(eq=False)
class _Batch:
    requests: list[Message]
    full: Latch = field(default_factory=lambda: Latch(False))
    accepted: Deferred[None, RpcClientError] = field(default_factory=Deferred[None, RpcClientError])
    done: Deferred[_Pending, RpcClientError] = field(
        default_factory=Deferred[_Pending, RpcClientError]
    )


class _Batcher:
    """The open batch of each client. A batch runs in its client's scope,
    not in a caller, so interrupting one caller does not cancel the HTTP
    request of the others; the scope closes when the client stops."""

    __slots__ = ("_batches", "_exchange", "_options", "_scopes")

    def __init__(self, exchange: _HttpExchange, options: Batch) -> None:
        self._exchange = exchange
        self._options = options
        self._batches: dict[int, _Batch] = {}
        self._scopes: dict[int, CloseableScope] = {}

    def _close_batch(self, client_id: int, batch: _Batch) -> None:
        if self._batches.get(client_id) is batch:
            del self._batches[client_id]

    def _run(self, client_id: int, batch: _Batch) -> Effect[None]:
        def send() -> Effect[_Pending, RpcClientError]:
            self._close_batch(client_id, batch)
            sent = self._exchange.send(client_id, batch.requests, batch.accepted)
            return _in_batch_span(sent, batch.requests)

        def settle(exit: Exit.Exit[_Pending, RpcClientError]) -> Effect[None]:
            self._close_batch(client_id, batch)
            accepted = exit if isinstance(exit, Exit.Failure) else Exit.succeed(None)
            return batch.accepted.done(accepted).and_then(batch.done.done(exit)).as_void()

        ready = sleep(self._options.window).race_first(batch.full.wait())
        return ready.flat_map(lambda _: suspend(send)).on_exit(settle).ignore()

    def send(self, client_id: int, request: Message) -> Effect[None, RpcClientError]:
        @gen
        def run():
            batch = self._batches.get(client_id)
            if batch is None:
                batch = _Batch([request])
                self._batches[client_id] = batch
                scope = self._scopes.get(client_id)
                if scope is None:
                    scope = self._scopes[client_id] = CloseableScope()
                yield from fork_in(self._run(client_id, batch), scope, start_immediately=True)
            else:
                batch.requests.append(request)
            if len(batch.requests) == self._options.max_size:
                self._close_batch(client_id, batch)
                batch.full.open_unsafe()
            # A notification ends when the HTTP request is accepted, not with the replies.
            if self._exchange.is_notification(request):
                yield from batch.accepted.wait()
                return (yield from self._exchange.acknowledge(client_id, request))
            pending = yield from batch.done.wait()
            return (yield from _request_exit(request, pending))

        return run

    def close(self, client_id: int) -> Effect[None]:
        scope = self._scopes.pop(client_id, None)
        return _VOID if scope is None else scope.close(Exit.succeed(None))


def make_protocol_http(
    client: HttpClientService[Any, Any], *, batch: Batch | None = None
) -> Effect[ClientProtocolService, Never, RpcSerialization]:
    """A client protocol POSTing to ``client`` (whose base URL is the
    server's): each request on its own, or with ``batch`` the requests a
    client makes together in one HTTP request."""

    def make() -> Effect[ClientProtocolService, Never, RpcSerialization]:
        batchers: list[_Batcher] = []

        def parts(
            write: WriteTo, _ids: set[int]
        ) -> Effect[ClientProtocolParts, Never, RpcSerialization]:
            def build(serialization: RpcSerializationService) -> ClientProtocolParts:
                exchange = _HttpExchange(client, serialization, write)
                if batch is None:
                    send = _unbatched(exchange)
                else:
                    batcher = _Batcher(exchange, batch)
                    batchers.append(batcher)
                    send = batcher.send

                def send_request(client_id: int, message: Message) -> Effect[None, RpcClientError]:
                    return send(client_id, message) if message.get("_tag") == "Request" else _VOID

                return ClientProtocolParts(send_request, False, serialization.codec_for)

            return RpcSerialization().map(build)

        def with_batches(protocol: ClientProtocolService) -> ClientProtocolService:
            if not batchers:
                return protocol
            batcher = batchers[0]

            def run(client_id: int, f: WriteResponse) -> Effect[Never]:
                return protocol.run(client_id, f).on_exit(lambda _: batcher.close(client_id))

            return ClientProtocolService(run, protocol.send, False, protocol.codec_for)

        return with_run_client(parts).map(with_batches)

    return suspend(make)


__all__ = ["Batch", "make_protocol_http"]
