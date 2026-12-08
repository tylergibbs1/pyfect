"""Ports of Effect's ``TestTerminal.test.ts`` (``effect/testing/TestTerminal``).

Each test's docstring is the Effect test title. ``TestTerminal.inputText`` is
``testing.input_text`` and ``TestTerminal.endInput`` is ``testing.end_input``.
"""

import pyfect as fx
from pyfect import scope, testing
from pyfect.terminal import QuitError, Terminal
from pyfect.testing import TestTerminal


@testing.effect
def test_read_line_returns_scripted_lines_then_the_partial_line_then_quits():
    """readLine returns scripted lines, then the partial line, then quits"""

    @fx.gen
    def body():
        terminal = yield from Terminal()
        yield from testing.input_text("first\nsecond")

        assert (yield from terminal.read_line) == "first"
        assert (yield from terminal.read_line) == "second"
        assert isinstance((yield from terminal.read_line.flip()), QuitError)

    yield from body.pipe(fx.provide(TestTerminal.layer()))


@testing.effect
def test_open_input_waits_for_more_input_until_end_input():
    """open input waits for more input until endInput"""

    @fx.gen
    def body():
        terminal = yield from Terminal()
        fiber = yield from terminal.read_line.fork()
        yield from fx.yield_now()
        yield from testing.input_text("partial")
        yield from testing.end_input

        assert (yield from fiber.join()) == "partial"

    yield from body.pipe(fx.provide(TestTerminal.layer(open=True)))


@testing.effect
def test_input_left_unread_by_a_closed_reader_goes_to_the_next_waiting_reader():
    """input left unread by a closed reader goes to the next waiting reader"""

    @fx.gen
    def body():
        terminal = yield from Terminal()
        reader_scope = yield from scope.make()
        yield from terminal.read_input.pipe(scope.provide(reader_scope))
        yield from testing.input_text("x\n")
        fiber = yield from terminal.read_line.fork()
        yield from fx.yield_now()
        yield from reader_scope.close(fx.Success(None))

        assert (yield from fiber.join()) == "x"

    yield from body.pipe(fx.provide(TestTerminal.layer(open=True)))


@testing.effect
def test_a_test_terminal_reports_its_size_and_records_what_is_displayed():
    @fx.gen
    def body():
        terminal = yield from Terminal()
        assert (yield from terminal.columns) == 100
        assert (yield from terminal.rows) == 30
        yield from terminal.display("a")
        yield from terminal.display("b")
        assert (yield from testing.terminal_output) == ["a", "b"]

    yield from body.pipe(fx.provide(TestTerminal.layer(columns=100, rows=30)))


def test_test_terminal_dies_when_another_terminal_is_provided():
    from pyfect import layer
    from pyfect.terminal import TerminalService

    other = TerminalService(
        columns=fx.succeed(1),
        rows=fx.succeed(1),
        size=fx.never,
        read_input=fx.never,
        read_line=fx.never,
        display=lambda _: fx.void,
    )
    exit = fx.run_sync_exit(testing.end_input.pipe(fx.provide(layer.succeed(Terminal, other))))
    assert isinstance(exit, fx.Failure)
