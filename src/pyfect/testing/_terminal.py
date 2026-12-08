"""``TestTerminal``: a ``Terminal`` that reads scripted input and records what is displayed
(Effect's ``effect/testing/TestTerminal``)."""

from __future__ import annotations

import threading
from collections.abc import Generator
from typing import Any, Never, cast, final

from pyfect._core import Effect, _Succeed
from pyfect.effect import die, gen, sync
from pyfect.errors import Done
from pyfect.layer import Layer
from pyfect.layer import effect as layer_effect
from pyfect.queue import Dequeue, Queue
from pyfect.scope import Scope, acquire_release, scoped
from pyfect.terminal import QuitError, Size, Terminal, TerminalService, UserInput
from pyfect.terminal._service import Key, default_should_quit

type _Reader = Queue[UserInput, Done]


@final
class TestTerminal(TerminalService):
    """A ``Terminal`` whose input is a script the test queues with ``input_text`` and
    ``input_key``, and whose ``display`` records each chunk for ``output``.

    Each reader (a ``read_input`` scope or a ``read_line``) takes the scripted input that is
    still unread, the oldest reader first. Input a reader leaves unread goes back to the script
    when its scope closes, so one script can feed several prompts in a row. Escape, Ctrl+C and
    Ctrl+D are delivered and then end input for the reader that gets them. Input is finite: a
    reader that has taken the whole script ends, so a prompt that still needs input fails with
    ``QuitError``. With ``open=True`` readers wait for more input until ``end_input``.

        @testing.effect
        def test_pick():
            yield from testing.input_key("down")
            yield from testing.input_key("enter")
            picked = yield from prompt.select([Choice("Alpha", "a"), Choice("Beta", "b")])
            assert picked == "b"

    run with ``fx.provide(TestTerminal.layer())``.
    """

    __test__ = False  # not a pytest test class
    __slots__ = ("_end", "_lock", "_open", "_output", "_readers", "_script")

    def __init__(self, *, columns: int = 80, rows: int = 24, open: bool = False) -> None:
        self._lock = threading.Lock()
        self._open = open
        self._script: list[UserInput] = []
        # The waiting readers, oldest first (a dict keeps insertion order).
        self._readers: dict[_Reader, None] = {}
        self._output: list[str] = []

        def display(text: str) -> Effect[None]:
            return sync(lambda: self._output.append(text))

        @gen
        def size() -> Generator[Effect[Any, Any, Any], Any, Dequeue[Size, Done]]:
            sizes = yield from acquire_release(
                Queue[Size, Done].unbounded(), lambda queue, _: queue.end()
            )
            yield from sizes.offer(Size(columns, rows))
            return sizes

        read_input = acquire_release(
            Queue[UserInput, Done].unbounded().tap(lambda reader: sync(lambda: self._add(reader))),
            lambda reader, _: reader.clear().flat_map(
                lambda unread: sync(lambda: self._release(reader, unread))
            ),
        )
        super().__init__(
            columns=_Succeed(columns),
            rows=_Succeed(rows),
            size=size,
            read_input=cast("Effect[Dequeue[UserInput, Done], Never, Scope]", read_input),
            read_line=scoped(read_input.flat_map(_read_line)),
            display=display,
        )

    @staticmethod
    def layer(*, columns: int = 80, rows: int = 24, open: bool = False) -> Layer[Terminal]:
        """A fresh ``TestTerminal`` as the ``Terminal``, reporting ``columns`` and ``rows``;
        ``open`` keeps input open after the script runs out, until ``end_input``."""
        return layer_effect(
            Terminal, sync(lambda: TestTerminal(columns=columns, rows=rows, open=open))
        )

    def input_text(self, text: str) -> Effect[None]:
        """Queue one key press per character of ``text``; ``"\\n"`` is ``enter`` and ``"\\r"``
        is ``return``."""
        return sync(lambda: self._enqueue([_text_input(char) for char in text]))

    def input_key(
        self, name: str, *, ctrl: bool = False, meta: bool = False, shift: bool = False
    ) -> Effect[None]:
        """Queue one key press. Only a one-character ``name`` types a character."""
        return sync(lambda: self._enqueue([_key_input(name, ctrl, meta, shift)]))

    @property
    def end_input(self) -> Effect[None]:
        """End input once the queued script has been read (for ``open=True``)."""
        return sync(self._end_input)

    @property
    def output(self) -> Effect[list[str]]:
        """Every chunk given to ``display``, in order."""
        return sync(lambda: list(self._output))

    def _enqueue(self, inputs: list[UserInput]) -> None:
        with self._lock:
            self._script.extend(inputs)
            self._deliver()

    def _end_input(self) -> None:
        with self._lock:
            self._open = False
            self._deliver()

    def _add(self, reader: _Reader) -> None:
        with self._lock:
            self._readers[reader] = None
            self._deliver()

    def _release(self, reader: _Reader, unread: list[UserInput]) -> None:
        with self._lock:
            self._readers.pop(reader, None)
            reader.end_unsafe()
            self._script[:0] = unread
            self._deliver()

    def _deliver(self) -> None:
        """Hand the script to the oldest reader until its input ends (a quit key, or the
        script runs out while input is not open), then to the next. Holds ``_lock``."""
        for reader in list(self._readers):
            quit = next(
                (i for i, event in enumerate(self._script) if default_should_quit(event)), None
            )
            end = len(self._script) if quit is None else quit + 1
            for event in self._script[:end]:
                reader.offer_unsafe(event)
            del self._script[:end]
            if quit is None and self._open:
                return
            reader.end_unsafe()
            del self._readers[reader]


def _read_line(reader: Dequeue[UserInput, Done]) -> Effect[str, QuitError]:
    @gen
    def body() -> Generator[Effect[Any, Any, Any], Any, str]:
        line = ""
        while True:
            event = yield from reader.take().option()
            if event is None:
                if line:
                    return line
                return (yield from QuitError())
            value = event.value
            if default_should_quit(value):
                return (yield from QuitError())
            if value.key.name in ("enter", "return"):
                return line
            if value.input is not None:
                line += value.input

    return body


def _key_input(name: str, ctrl: bool, meta: bool, shift: bool) -> UserInput:
    return UserInput(name if len(name) == 1 else None, Key(name, ctrl=ctrl, meta=meta, shift=shift))


def _text_input(char: str) -> UserInput:
    name = "enter" if char == "\n" else "return" if char == "\r" else char
    return _key_input(name, False, False, False)


def _check(service: TerminalService) -> Effect[TestTerminal]:
    if isinstance(service, TestTerminal):
        return _Succeed(service)
    return die(
        TypeError(
            f"the current terminal is a {type(service).__name__}, not a TestTerminal; provide "
            "TestTerminal.layer()"
        )
    )


def test_terminal() -> Effect[TestTerminal, Never, Terminal]:
    """The ``TestTerminal`` provided as the ``Terminal``; dies if another terminal is."""
    return Terminal().flat_map(_check)


def input_text(text: str) -> Effect[None, Never, Terminal]:
    """``input_text`` on the provided ``TestTerminal``."""
    return test_terminal().flat_map(lambda terminal: terminal.input_text(text))


def input_key(
    name: str, *, ctrl: bool = False, meta: bool = False, shift: bool = False
) -> Effect[None, Never, Terminal]:
    """``input_key`` on the provided ``TestTerminal``."""
    return test_terminal().flat_map(
        lambda terminal: terminal.input_key(name, ctrl=ctrl, meta=meta, shift=shift)
    )


end_input: Effect[None, Never, Terminal] = test_terminal().flat_map(lambda t: t.end_input)
"""``end_input`` on the provided ``TestTerminal``."""

terminal_output: Effect[list[str], Never, Terminal] = test_terminal().flat_map(lambda t: t.output)
"""``output`` of the provided ``TestTerminal``."""
