"""The reads, writes and close the operating system is asked for on one open file."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from functools import partial
from typing import Any, Literal

import pytest

from pyfect.file_system import File, LiveFile

type Name = Literal["pread", "pwrite", "read", "write"]
type Answer = Callable[..., Any]
"""Stands in for a call: given the real function, then the call's arguments."""

_NAMES: tuple[Name, ...] = ("pread", "pwrite", "read", "write")


class OsCalls:
    """Records the calls on the file ``watch`` was given, until its descriptor closes. Make it
    before the file opens (that takes ``os.close``). Calls on any other descriptor go
    straight through."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.made: list[tuple[Name, int | None]] = []
        """Each call's name, with its position if it has one."""
        self.closed = threading.Event()
        self._fd: int | None = None
        self._answers: dict[Name, list[Answer]] = {name: [] for name in _NAMES}
        for name in _NAMES:
            monkeypatch.setattr(os, name, partial(self._call, name, getattr(os, name)))
        monkeypatch.setattr(os, "close", partial(self._close, os.close))

    def watch(self, file: File) -> None:
        assert isinstance(file, LiveFile)
        self._fd = file.fd

    def next(self, name: Name, answer: Answer) -> None:
        """Let ``answer`` stand in for the next call of ``name`` not yet answered."""
        self._answers[name].append(answer)

    def names(self) -> list[Name]:
        return [name for name, _ in self.made]

    def _call(self, name: Name, real: Callable[..., Any], fd: int, *args: Any) -> Any:
        if fd != self._fd:
            return real(fd, *args)
        self.made.append((name, args[1] if name in ("pread", "pwrite") else None))
        answers = self._answers[name]
        return answers.pop(0)(real, fd, *args) if answers else real(fd, *args)

    def _close(self, real: Callable[[int], None], fd: int) -> None:
        watched = fd == self._fd
        if watched:
            self._fd = None  # its number is free for another file once closed
        real(fd)
        if watched:
            self.closed.set()
