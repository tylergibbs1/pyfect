"""The standard streams as a transport of an RPC server (Effect's
``makeProtocolStdio``). One client, id 0: its messages come from ``Stdio.stdin``
and its responses go to ``Stdio.stdout``. The end of input ends the client; once
its requests are answered and written the fiber that made the protocol (a
``.launch()``) is interrupted, so the program ends. It ends too when a response
cannot be written."""

from __future__ import annotations

from typing import Any, Literal, Never, cast

from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect.cause import Cause
from pyfect.context import Context
from pyfect.effect import current_fiber, gen, provide_service, succeed, void
from pyfect.errors import Done
from pyfect.exit import Exit, Success
from pyfect.layer import Layer
from pyfect.layer import effect as layer_effect
from pyfect.logger import LogToStderr, log_error
from pyfect.queue import Queue
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc._receiver import Receiver
from pyfect.rpc.message import EofEncoded, response_defect_encoded
from pyfect.rpc.serialization import Frame, RpcSerialization
from pyfect.rpc.server._protocol import (
    Message,
    ProtocolParts,
    ServerProtocol,
    ServerProtocolService,
    WriteRequest,
    with_run,
)
from pyfect.rpc.server._serialized import encode_defect_for, refusal_for
from pyfect.run import InterruptExitCode
from pyfect.schedule import spaced
from pyfect.scope import Scope, fork_scoped
from pyfect.stdio import Stdio
from pyfect.stream import from_queue

_CLIENT = 0
_OUTPUT_BUFFER = 8
_RETRY_EVERY = "500 millis"
_EOF: EofEncoded = {"_tag": "Eof"}

type OnStdinEnd = Literal["drain", "interrupt"]
"""What a stdio server does when standard input ends (Effect's ``onStdinEnd``): ``"drain"``
answers the requests in flight and then stops; ``"interrupt"`` writes what is queued, stops
and interrupts the requests in flight, without answering them or calling ``on_disconnect``."""


def make_protocol_stdio(
    *, on_stdin_end: OnStdinEnd = "drain"
) -> Effect[ServerProtocolService, Never, Stdio | RpcSerialization | Scope]:
    """A server protocol over ``Stdio``, for the current scope."""

    @gen
    def make():
        stdio = yield from Stdio()
        fiber = yield from current_fiber()
        serialization = yield from RpcSerialization()
        encode_defect = encode_defect_for(serialization.codec_for)
        refusal = refusal_for(serialization.codec_for)

        def parts(write: WriteRequest) -> Effect[ProtocolParts, Never, Any]:
            @gen
            def build():
                output = yield from Queue[Frame, Done].bounded(_OUTPUT_BUFFER)
                errors: list[object] = []
                parser = Receiver(serialization, on_decode_error=errors.append)

                def send(_client: int, response: Message) -> Effect[None]:
                    encoded = parser.encode(response)
                    return succeed(None) if encoded is None else output.offer(encoded).as_void()

                def on_input(data: bytes) -> Effect[None]:
                    received = parser.receive(data)
                    # Decode failures are answered, not raised: a failure would resubscribe to
                    # stdin and lose the rest of the input (Effect #10579).
                    failed = errors.copy()
                    errors.clear()

                    @gen
                    def each():
                        for error in failed:
                            defect = response_defect_encoded(encode_defect(error))
                            yield from send(_CLIENT, cast("Message", defect))
                        for item in received:
                            match item:
                                case TooLarge():
                                    yield from refusal(item).flat_map(
                                        lambda refused: send(_CLIENT, refused)
                                    )
                                case Undecodable(error=error):
                                    defect = response_defect_encoded(encode_defect(error))
                                    yield from send(_CLIENT, cast("Message", defect))
                                case _:
                                    yield from write(_CLIENT, cast("Message", item))

                    return each

                yield from fork_scoped(
                    stdio.stdin.run_for_each(on_input)
                    .sandbox()
                    .tap_error(log_error)
                    .retry(spaced(_RETRY_EVERY))
                    .flat_map(
                        lambda _: (
                            output.end().as_void()
                            if on_stdin_end == "interrupt"
                            else write(_CLIENT, cast("Message", _EOF))
                        )
                    )
                )
                yield from fork_scoped(
                    from_queue(output)
                    .run(stdio.stdout())
                    # Not retried, as the response that failed has left the queue already.
                    # Writers waiting for room are let go, or they would hold up the end.
                    .ensuring(output.shutdown())
                    .on_exit(lambda exit: _end_server(fiber, exit))
                )

                return ProtocolParts(
                    disconnects=(yield from Queue[int].unbounded()),
                    send=send,
                    end=lambda _client: output.end().as_void(),
                    supports_ack=serialization.supports_control_messages,
                    supports_span_propagation=True,
                    codec_for=serialization.codec_for,
                    client_ids=succeed(frozenset({_CLIENT})),
                )

            return build

        return (yield from with_run(parts))

    return make


def _end_server(server: Fiber[Any, Any], output: Exit[Any, Any]) -> Effect[None]:
    """Ends the server once its output stops: with exit code 0 once the output has drained,
    as ``end_failed`` after a failed write, and not at all when the output was interrupted,
    as the server is ending already."""
    if isinstance(output, Success):
        done = server.interrupt_as(None, Context.make(InterruptExitCode, 0))
        return done.fork_daemon(start_immediately=True).as_void()
    return void if output.cause.has_interrupts_only else end_failed(server, output.cause)


def end_failed(server: Fiber[Any, Any], cause: Cause[object]) -> Effect[None]:
    """Interrupts a server that failed, with exit code 1. The interruption would hide why, so
    that is logged first, to standard error."""
    ended = server.interrupt_as(None, Context.make(InterruptExitCode, 1))
    logged = log_error(cause).pipe(provide_service(LogToStderr, True))
    return logged.ensuring(ended).fork_daemon(start_immediately=True).as_void()


layer_protocol_stdio: Layer[ServerProtocol, Never, Stdio | RpcSerialization] = layer_effect(
    ServerProtocol, make_protocol_stdio()
)
"""A server protocol over the current ``Stdio``: requests are read from
standard input and responses written to standard output. Once input has
ended and the last response is written, it interrupts the fiber that built
it, as Effect's ``layerProtocolStdio`` does, so a launched server under
``run_main`` exits 0. A response that cannot be written is logged to standard
error and ends it with exit code 1."""


def layer_protocol_stdio_with(
    *, on_stdin_end: OnStdinEnd = "drain"
) -> Layer[ServerProtocol, Never, Stdio | RpcSerialization]:
    """``layer_protocol_stdio`` with options (Effect's ``layerProtocolStdio(options)``).
    Each call is a layer of its own, so two servers in one graph get two protocols."""
    return layer_effect(ServerProtocol, make_protocol_stdio(on_stdin_end=on_stdin_end))


__all__ = ["OnStdinEnd", "layer_protocol_stdio", "layer_protocol_stdio_with", "make_protocol_stdio"]
