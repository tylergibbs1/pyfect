"""Command-line arguments and standard input and output as a service
(Effect's ``Stdio``).

``StdioService`` holds the arguments, whether each standard stream is a
terminal, sinks writing to standard output and error, and standard input as
a byte stream::

    io = yield from Stdio()
    yield from stream.make("hello\\n").run(io.stdout())

``layer`` is the process's (``sys.argv[1:]``, ``sys.stdin`` / ``stdout`` /
``stderr``, read when used, so a replaced ``sys.stdout`` is seen);
``layer_test`` builds one for tests from the parts a test cares about.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import IO, Any, Literal, Never, Protocol, Self

from pyfect import sink as sink_
from pyfect import stream as stream_
from pyfect._blocking_pool import pool
from pyfect._core import WOKEN, Effect
from pyfect._effect_args import require_effect
from pyfect._js import text_encode
from pyfect._os_wait import Cancel, Resume, os_wait
from pyfect._service_copy import replaced
from pyfect.cause import die
from pyfect.context import Tag
from pyfect.effect import fail, fail_cause, succeed, suspend, sync, try_blocking
from pyfect.errors import Done
from pyfect.layer import Layer
from pyfect.layer import succeed as layer_succeed
from pyfect.platform_error import PlatformError, system_error
from pyfect.sink import Sink
from pyfect.stream import Stream
from pyfect.stream._base import require_stream

type Output = Sink[None, str | bytes, Never, PlatformError]


class OutputSink(Protocol):
    """Makes a sink writing to an output stream. With ``end_on_done`` the
    stream is closed once the sink's input ends."""

    def __call__(self, *, end_on_done: bool = False) -> Output: ...


def _false() -> Effect[bool]:
    return succeed(False)


_NOT_A_TERMINAL: Effect[bool] = _false()


class StdioService:
    """Effect's ``Stdio``; the constructor is ``Stdio.make`` (terminal
    checks default to ``False``)."""

    __slots__ = (
        "_args",
        "_stderr",
        "_stderr_is_terminal",
        "_stdin",
        "_stdin_is_terminal",
        "_stdout",
        "_stdout_is_terminal",
    )

    def __replace__(self, **changes: Any) -> Self:
        """A copy with ``changes`` to the constructor's arguments (``copy.replace``)."""
        return replaced(self, changes)

    def __init__(
        self,
        *,
        args: Effect[tuple[str, ...]],
        stdout: OutputSink,
        stderr: OutputSink,
        stdin: Stream[bytes, PlatformError],
        stdin_is_terminal: Effect[bool] = _NOT_A_TERMINAL,
        stdout_is_terminal: Effect[bool] = _NOT_A_TERMINAL,
        stderr_is_terminal: Effect[bool] = _NOT_A_TERMINAL,
    ) -> None:
        for name, value in (
            ("args", args),
            ("stdin_is_terminal", stdin_is_terminal),
            ("stdout_is_terminal", stdout_is_terminal),
            ("stderr_is_terminal", stderr_is_terminal),
        ):
            require_effect(value, name)
        require_stream(stdin, "stdin")
        self._args = args
        self._stdout = stdout
        self._stderr = stderr
        self._stdin = stdin
        self._stdin_is_terminal = stdin_is_terminal
        self._stdout_is_terminal = stdout_is_terminal
        self._stderr_is_terminal = stderr_is_terminal

    @property
    def args(self) -> Effect[tuple[str, ...]]:
        """The program's command-line arguments, without the program name.
        Never fails."""
        return self._args

    def stdout(self, *, end_on_done: bool = False) -> Output:
        """A sink writing text and bytes to standard output; with
        ``end_on_done``, standard output is closed once the sink's input
        ends. The sink fails with a ``PlatformError`` when a write does."""
        return self._stdout(end_on_done=end_on_done)

    def stderr(self, *, end_on_done: bool = False) -> Output:
        """A sink writing text and bytes to standard error; with
        ``end_on_done``, standard error is closed once the sink's input
        ends. The sink fails with a ``PlatformError`` when a write does."""
        return self._stderr(end_on_done=end_on_done)

    @property
    def stdin(self) -> Stream[bytes, PlatformError]:
        """Standard input as a stream of byte chunks, ending at end of
        input; fails with a ``PlatformError`` when a read does."""
        return self._stdin

    @property
    def stdin_is_terminal(self) -> Effect[bool]:
        """Whether standard input is attached to a terminal. Never fails."""
        return self._stdin_is_terminal

    @property
    def stdout_is_terminal(self) -> Effect[bool]:
        """Whether standard output is attached to a terminal. Never
        fails."""
        return self._stdout_is_terminal

    @property
    def stderr_is_terminal(self) -> Effect[bool]:
        """Whether standard error is attached to a terminal. Never
        fails."""
        return self._stderr_is_terminal


class Stdio(Tag[StdioService]):
    """The standard input and output a program uses."""


def _drain(*, end_on_done: bool = False) -> Output:
    return sink_.drain


def layer_test(
    *,
    args: Effect[tuple[str, ...]] | None = None,
    stdout: OutputSink = _drain,
    stderr: OutputSink = _drain,
    stdin: Stream[bytes, PlatformError] | None = None,
    stdin_is_terminal: Effect[bool] | None = None,
    stdout_is_terminal: Effect[bool] | None = None,
    stderr_is_terminal: Effect[bool] | None = None,
) -> Layer[Stdio]:
    """A ``Stdio`` for tests: no arguments, output drained, empty input and
    no terminals, unless given."""
    return layer_succeed(
        Stdio,
        StdioService(
            args=succeed(()) if args is None else args,
            stdout=stdout,
            stderr=stderr,
            stdin=stream_.empty if stdin is None else stdin,
            stdin_is_terminal=_false() if stdin_is_terminal is None else stdin_is_terminal,
            stdout_is_terminal=_false() if stdout_is_terminal is None else stdout_is_terminal,
            stderr_is_terminal=_false() if stderr_is_terminal is None else stderr_is_terminal,
        ),
    )


# --- the process's standard streams ---------------------------------------------

type _Method = Literal["stdin", "stdout", "stderr"]


def _stream(method: _Method) -> IO[Any] | None:
    return getattr(sys, method)


def _is_terminal(method: _Method) -> Effect[bool]:
    def check() -> bool:
        target = _stream(method)
        try:
            return target is not None and target.isatty()
        except ValueError:
            return False

    return sync(check)


def _error(method: _Method) -> Callable[[Exception], PlatformError]:
    return lambda cause: system_error("Unknown", module="Stdio", method=method, cause=cause)


def _write(method: _Method, chunk: str | bytes) -> None:
    target = _stream(method)
    if target is None:
        return
    if isinstance(chunk, str):
        target.write(chunk)
    else:
        binary: IO[bytes] | None = getattr(target, "buffer", None)
        if binary is None:
            target.write(chunk.decode(errors="replace"))
        else:
            target.flush()
            binary.write(chunk)
            binary.flush()
    target.flush()


def _close(method: _Method) -> None:
    target = _stream(method)
    if target is not None:
        target.close()


def _output(method: Literal["stdout", "stderr"]) -> OutputSink:
    def make(*, end_on_done: bool = False) -> Output:
        def each(chunk: str | bytes) -> Effect[None, PlatformError]:
            return try_blocking(lambda: _write(method, chunk), _error(method))

        write: Output = sink_.for_each(each)
        if not end_on_done:
            return write
        return write.flat_map(
            lambda _: sink_.from_effect(try_blocking(lambda: _close(method), _error(method)))
        )

    return make


def _read_chunk(source: IO[Any] | None) -> bytes:
    if source is None:
        return b""
    binary: IO[bytes] | None = getattr(source, "buffer", None)
    if binary is None:
        return text_encode(str(source.readline()))
    read1: Callable[[int], bytes] | None = getattr(binary, "read1", None)
    return binary.read(65536) if read1 is None else read1(65536)


class _Read:
    """A read of ``source`` on a blocking thread, and a future for each pull waiting for it,
    whose callback wakes the pull. Interrupting them leaves the read running: its
    ``outcome`` (``None`` until it finishes) stays until a pull claims it."""

    __slots__ = ("outcome", "source", "waiting")

    def __init__(self, source: IO[Any] | None, first: Future[None]) -> None:
        self.source = source
        self.waiting = [first]
        self.outcome: tuple[bytes | BaseException] | None = None

    def run(self) -> None:
        try:
            outcome = _read_chunk(self.source)
        except BaseException as error:
            self._finish(error)  # the pull that claims it fails with it
            raise
        self._finish(outcome)

    def _finish(self, outcome: bytes | BaseException) -> None:
        with _Shared.lock:
            self.outcome = (outcome,)
            waiting, self.waiting = self.waiting, []
        for pull in waiting:
            # A wake-up that raises (its run's loop has closed) is logged by the future,
            # and the pulls after it are still woken.
            pull.set_result(None)


class _Shared:
    """The process's unclaimed reads, at most one per ``sys.stdin`` object. They are found by
    identity, as the object may be unhashable or allow no weak references. ``lock`` guards
    ``reads`` and what each read holds, and is never held while a fiber is woken."""

    lock = threading.Lock()
    reads: tuple[_Read, ...] = ()


def _reset_after_fork() -> None:
    # A forked child has none of the parent's threads, so no read of theirs ends there.
    _Shared.lock = threading.Lock()
    _Shared.reads = ()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _read_of(source: IO[Any] | None) -> _Read | None:
    return next((read for read in _Shared.reads if read.source is source), None)


def _claim(source: IO[Any] | None) -> tuple[bytes | BaseException] | None:
    """The outcome of ``source``'s finished read, which no other pull gets from now on."""
    with _Shared.lock:
        read = _read_of(source)
        if read is None or read.outcome is None:
            return None
        _Shared.reads = tuple(other for other in _Shared.reads if other is not read)
        # An error's traceback holds ``read``: without this, each would keep the other.
        outcome, read.outcome = read.outcome, None
        return outcome


def _wait_for_read(source: IO[Any] | None) -> Effect[None]:
    """Wait for the read of ``source``, starting one if there is none."""

    def register(resume: Resume[None, Never]) -> Cancel | None:
        woken: Future[None] = Future()
        woken.add_done_callback(lambda _: resume(WOKEN))
        with _Shared.lock:
            read = _read_of(source)
            if read is None:
                read = _Read(source, woken)
                pool().submit(read.run)
                _Shared.reads = (*_Shared.reads, read)
            elif read.outcome is None:
                read.waiting.append(woken)
            joined = read if read.outcome is None else None
        if joined is None:
            resume(WOKEN)
            return None

        def forget() -> None:
            with _Shared.lock:
                if woken in joined.waiting:
                    joined.waiting.remove(woken)

        return forget

    return os_wait(register, waits_for="work")


def _pull(source: IO[Any] | None) -> Effect[tuple[bytes, ...], PlatformError | Done]:
    """The next chunk of ``source``. A woken pull tries again, and one of them claims the
    result, as an exit in the same step; the others wait for another read."""
    return suspend(lambda: _attempt(source))


def _attempt(source: IO[Any] | None) -> Effect[tuple[bytes, ...], PlatformError | Done]:
    claimed = _claim(source)
    if claimed is None:
        return _wait_for_read(source).flat_map(lambda _: _pull(source))
    (outcome,) = claimed
    if isinstance(outcome, Exception):
        return fail(_error("stdin")(outcome))
    if isinstance(outcome, BaseException):
        return fail_cause(die(outcome))
    return succeed((outcome,)) if outcome else fail(Done())


def _pull_stdin() -> Effect[tuple[bytes, ...], PlatformError | Done]:
    try:
        source = _stream("stdin")
    except AttributeError as cause:
        return fail(_error("stdin")(cause))
    return _pull(source)


live = StdioService(
    args=sync(lambda: tuple(sys.argv[1:])),
    stdout=_output("stdout"),
    stderr=_output("stderr"),
    stdin=stream_.from_pull(succeed(suspend(_pull_stdin))),
    stdin_is_terminal=_is_terminal("stdin"),
    stdout_is_terminal=_is_terminal("stdout"),
    stderr_is_terminal=_is_terminal("stderr"),
)
"""The process's arguments and standard streams. Reads and writes run on a
worker thread. An interrupted read leaves its thread waiting for input, and
what it reads goes to the next pull of ``stdin``. Code that reads
``sys.stdin`` itself, or a child that inherits it, can't get those bytes."""

layer: Layer[Stdio] = layer_succeed(Stdio, live)
"""The live ``Stdio``: the process's arguments and standard streams."""

__all__ = [
    "Output",
    "OutputSink",
    "Stdio",
    "StdioService",
    "layer",
    "layer_test",
    "live",
]
