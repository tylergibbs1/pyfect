"""Ports of Effect's ``Stdio.test.ts`` and ``NodeStdio.test.ts``.

Each test's docstring is the Effect test title. ``Stdio.make`` is the
``StdioService`` constructor; Node's ``isTTY`` property is ``isatty()`` on
the ``sys`` streams, replaced here with ``monkeypatch``.
"""

import io
import subprocess
import sys
import textwrap
import threading

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

import pyfect as fx
from pyfect import sink, stdio, stream, testing
from pyfect.stdio import Stdio, StdioService


def _drain(*, end_on_done: bool = False) -> stdio.Output:
    return sink.drain


@testing.effect
def test_make_defaults_stderr_terminal_state_to_false():
    """make defaults stderr terminal state to false"""
    service = StdioService(
        args=fx.succeed(()),
        stdin=stream.empty,
        stdout=_drain,
        stderr=_drain,
        stdout_is_terminal=fx.succeed(True),
    )
    assert not (yield from service.stderr_is_terminal)


@testing.effect
def test_layer_test_defaults_terminal_state_to_false():
    """layerTest defaults terminal state to false"""
    service = yield from Stdio().pipe(fx.provide(stdio.layer_test()))
    assert not (yield from service.stdin_is_terminal)
    assert not (yield from service.stdout_is_terminal)
    assert not (yield from service.stderr_is_terminal)


@testing.effect
def test_layer_test_allows_terminal_state_overrides():
    """layerTest allows terminal state overrides"""
    test_layer = stdio.layer_test(
        stdin_is_terminal=fx.succeed(True),
        stdout_is_terminal=fx.succeed(True),
        stderr_is_terminal=fx.succeed(True),
    )
    service = yield from Stdio().pipe(fx.provide(test_layer))
    assert (yield from service.stdin_is_terminal)
    assert (yield from service.stdout_is_terminal)
    assert (yield from service.stderr_is_terminal)


class _Tty(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


def test_reads_terminal_state_when_the_effects_run(monkeypatch: pytest.MonkeyPatch):
    """NodeStdio / reads terminal state when the effects run"""
    service = fx.run_blocking(Stdio().pipe(fx.provide(stdio.layer)))
    checks = fx.all(
        service.stdin_is_terminal, service.stdout_is_terminal, service.stderr_is_terminal
    )

    def set_tty(stdin: bool, stdout: bool, stderr: bool | None) -> None:
        monkeypatch.setattr("sys.stdin", _Tty(stdin))
        monkeypatch.setattr("sys.stdout", _Tty(stdout))
        monkeypatch.setattr("sys.stderr", None if stderr is None else _Tty(stderr))

    set_tty(False, False, True)
    assert fx.run_blocking(checks) == (False, False, True)
    set_tty(True, True, False)
    assert fx.run_blocking(checks) == (True, True, False)
    set_tty(False, True, None)
    assert not fx.run_blocking(service.stderr_is_terminal)


_NODE_STDIO = textwrap.dedent(
    """
    import pyfect as fx
    from pyfect import stdio

    @fx.gen
    def program():
        io = yield from stdio.Stdio()
        echo_chunk = io.stdin.take(1).run(io.stdout())
        yield from echo_chunk
        yield from fx.sleep("20 millis")
        yield from echo_chunk
        yield from io.stdin.run_drain().timeout_option("50 millis")

    fx.run_blocking(program.pipe(fx.provide(stdio.layer)))
    """
)


def test_exits_when_stdin_consumers_stop_while_the_pipe_stays_open():
    """NodeStdio / exits when stdin consumers stop while the pipe stays open and supports later reads"""  # noqa: E501
    # Both reads finish before the interrupted one, and nothing reads after it, so this can't
    # see input an interrupted read takes: test_stdio_interrupted_read.py covers that.
    with subprocess.Popen(
        [sys.executable, "-c", _NODE_STDIO], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as child:
        assert child.stdin is not None
        assert child.stdout is not None
        stop = threading.Timer(SUBPROCESS_TIMEOUT, child.kill)
        stop.start()
        try:
            child.stdin.write(b"a")
            child.stdin.flush()
            written = child.stdout.read(1)
            child.stdin.write(b"b")
            child.stdin.flush()
            written += child.stdout.read()
            assert (child.wait(), written) == (0, b"ab")
        finally:
            stop.cancel()
            child.kill()
