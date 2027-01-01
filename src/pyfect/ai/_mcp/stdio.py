"""The stdio transport: one client, newline-delimited JSON-RPC on standard
input and output."""

from __future__ import annotations

from typing import Any, Never, cast

from pyfect import stream
from pyfect._concurrency import for_each
from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect.ai._mcp import batch, frames, liveness
from pyfect.ai._mcp.core import McpServer
from pyfect.ai._mcp.dispatch import Connection, ServerInfo, error_response
from pyfect.ai._mcp.ndjson import ndjson_lines
from pyfect.ai._mcp.outbox import Outbox
from pyfect.ai.mcp_protocol import Registry
from pyfect.ai.mcp_schema import InvalidRequest, JsonObject, ParseError
from pyfect.channel import LineTooLongError
from pyfect.effect import gen, provide_service, succeed, suspend, sync
from pyfect.errors import Done
from pyfect.logger import CurrentLogLevel, LogToStderr
from pyfect.platform_error import PlatformError
from pyfect.queue import Queue
from pyfect.rpc.serialization import DEFAULT_MAX_BUFFER_SIZE
from pyfect.rpc.server import OnStdinEnd
from pyfect.stdio import Stdio

_VOID: Effect[None] = succeed(None)
_OUTPUT_BUFFER = 8


def _encode(message: JsonObject) -> str:
    return frames.write(message) + "\n"


def _await_batch(fiber: Fiber[None, Never]) -> Effect[object]:
    return fiber.await_exit()


def _is_message(value: object) -> bool:
    """A JSON-RPC message: an object with a ``method``, ``result`` or ``error`` (Effect's
    ``isJsonRpcMessage``). Anything else is answered as an invalid request with no id."""
    return isinstance(value, dict) and any(key in value for key in ("method", "result", "error"))


def serve(
    info: ServerInfo, registry: Registry, *, on_stdin_end: OnStdinEnd = "drain"
) -> Effect[None, PlatformError, McpServer | Stdio]:
    """Serve the client on standard input until it ends, then let the
    requests still running finish (``on_stdin_end``). Standard output carries only the
    protocol: the console loggers write to standard error (``LogToStderr``),
    so a logged defect cannot corrupt it."""

    @gen
    def run():
        server = yield from McpServer()
        io = yield from Stdio()
        # Bounded, as in Effect's stdio protocol: a client that stops reading
        # holds up writers, so a subscription's backlog can overflow.
        # Each line with its message, so a progress notification that waited here past
        # its request's end is dropped (``liveness``).
        lines = Queue[tuple[str, object], Done](_OUTPUT_BUFFER)

        def write(message: JsonObject) -> Effect[None]:
            return lines.offer((_encode(message), message)).as_void()

        batches: list[Fiber[None, Never]] = []

        def write_batch(replies: list[JsonObject]) -> Effect[None]:
            return lines.offer((_encode(cast("Any", replies)), replies)).as_void()

        level = yield from CurrentLogLevel()
        connection = Connection(
            server,
            info,
            registry,
            server.next_client_id(),
            "stdio",
            default_log_level=level,
            streams=[Outbox(write)],
        )

        def unreadable() -> Effect[None]:
            return write(error_response(None, ParseError("Parse error")))

        def receive(line: str) -> Effect[None]:
            if not line.strip():
                return _VOID
            try:
                message: Any = frames.read(line)
            except ValueError:
                return unreadable()
            if isinstance(message, list):
                messages = cast("list[object]", message)
                if not batch.accepts(connection, messages):
                    return write(
                        error_response(None, InvalidRequest("JSON-RPC batches are not supported"))
                    )
                # On its own fiber: the batch may wait on answers still to be read.
                answered = batch.answer(connection, messages, write).flat_map(
                    lambda replies: write_batch(replies) if replies else _VOID
                )
                return answered.fork_daemon().map(batches.append)
            if not _is_message(message):
                return write(error_response(None, InvalidRequest("Invalid Request")))
            return connection.dispatch(message, write)

        writer = yield from (
            stream.from_queue(lines)
            .filter(lambda line: not liveness.dropped(line[1]))
            .map(lambda line: line[0])
            .run(io.stdout())
            # Writers waiting for room are let go, or they would wait for good.
            .ensuring(lines.shutdown())
            .fork()
        )
        server.connect(connection)
        reading = ndjson_lines(io.stdin.decode_text(), DEFAULT_MAX_BUFFER_SIZE).run_for_each(
            lambda line: unreadable() if isinstance(line, LineTooLongError) else receive(line)
        )
        finished = suspend(lambda: for_each(list(batches), _await_batch)).as_void()
        ended: Effect[None] = (
            # Nothing written after the queued output: the interrupted requests answer nothing.
            lines.end().and_then(writer.await_exit()).and_then(connection.close())
            if on_stdin_end == "interrupt"
            else connection.drain(complete_subscriptions=True)
            .and_then(finished)
            .and_then(connection.settled)
        )
        serving = yield from (
            reading.and_then(ended)
            .ensuring(
                sync(lambda: server.disconnect(connection.client_id)).and_then(connection.close())
            )
            .fork()
        )
        # A dead writer would leave every writer waiting on the bounded output. Only a writer
        # that ended early can interrupt anything: the output ends after serving has exited.
        yield from writer.await_exit().and_then(serving.interrupt()).fork()
        yield from serving.await_exit()
        yield from lines.end()
        yield from writer.join()
        yield from serving.join()

    return run.pipe(provide_service(LogToStderr, True))
