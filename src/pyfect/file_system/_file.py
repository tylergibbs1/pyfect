"""``LiveFile``: a ``File`` over an OS file descriptor.

The handle keeps its own cursor and reads and writes at positions
(``pread`` / ``pwrite``), so a positional read never moves it and
concurrent reads cannot disturb each other. In append mode writes go to
the end and leave the cursor where it is, as Effect's Node file does.

A pipe or FIFO has no positions: the first read or write at the cursor
fails with ``ESPIPE``, is tried again as a plain ``read`` or ``write``, and
the handle's later ones are plain too. They take or add the next bytes and
don't use the cursor, so operations that overlap may run in any order."""

from __future__ import annotations

import errno
import os
import threading
from collections.abc import Callable
from typing import Never

from pyfect._core import Effect
from pyfect._owned_fd import OwnedFd
from pyfect.effect import fail, succeed, suspend, void
from pyfect.file_system._errors import run
from pyfect.file_system._model import FileInfo, SeekMode
from pyfect.file_system._service import File
from pyfect.file_system._stat import file_info
from pyfect.platform_error import PlatformError, bad_argument, system_error

# Without pread / pwrite (Windows), a seek and a read must not interleave.
_seek_lock = threading.Lock()


def _read(fd: int, size: int, position: int | None) -> bytes:
    """At ``position``, or the next bytes if it is None. Those may take forever
    to come, so waiting for them never holds the lock."""
    if position is None:
        return os.read(fd, size)
    if hasattr(os, "pread"):
        return os.pread(fd, size, position)
    with _seek_lock:
        os.lseek(fd, position, os.SEEK_SET)
        return os.read(fd, size)


def _write(fd: int, data: bytes, position: int | None) -> int:
    """``_read``'s counterpart."""
    if position is None:
        return os.write(fd, data)
    if hasattr(os, "pwrite"):
        return os.pwrite(fd, data, position)
    with _seek_lock:
        os.lseek(fd, position, os.SEEK_SET)
        return os.write(fd, data)


def _read_into(fd: int, buffer: bytearray | memoryview, position: int | None) -> int:
    data = _read(fd, len(buffer), position)
    buffer[: len(data)] = data
    return len(data)


def _is_espipe(error: PlatformError) -> bool:
    return isinstance(error.cause, OSError) and error.cause.errno == errno.ESPIPE


def _itself(count: int) -> int:
    return count


def _before_start(method: str) -> Effect[Never, PlatformError]:
    return fail(
        bad_argument(
            module="FileSystem",
            method=method,
            description="Cannot read before the start of the file",
        )
    )


class LiveFile(File):
    """Its operations use the descriptor through ``owned``, which the
    scope that opened the file closes once they end."""

    __slots__ = ("_append", "_number", "_owned", "_position", "_sequential")

    def __init__(self, number: int, owned: OwnedFd[int], *, append: bool) -> None:
        self._number = number
        self._owned = owned
        self._append = append
        self._position = 0
        self._sequential = False

    @property
    def fd(self) -> int:
        return self._number

    def _run[A](self, method: str, work: Callable[[int], A]) -> Effect[A, PlatformError]:
        """``work`` on the descriptor, on a worker thread."""
        return run(method, self._number, lambda: self._owned.use(work))

    def _at_cursor[A](
        self, method: str, work: Callable[[int, int | None], A], count: Callable[[A], int]
    ) -> Effect[A, PlatformError]:
        """``work`` on the descriptor at the cursor, which then moves by ``count`` of the
        result. Once the descriptor has failed with ``ESPIPE``, the position is None."""

        def next_bytes() -> Effect[A, PlatformError]:
            return self._run(method, lambda fd: work(fd, None))

        def go() -> Effect[A, PlatformError]:
            if self._sequential:
                return next_bytes()
            start = self._position

            def advance(result: A) -> A:
                self._position = start + count(result)
                return result

            # The retry is a step of its own, so an interrupt before it prevents it: work
            # abandoned at its positional attempt reads and writes nothing.
            def switch(_: PlatformError) -> Effect[A, PlatformError]:
                self._sequential = True
                return next_bytes()

            return (
                self._run(method, lambda fd: work(fd, start))
                .map(advance)
                .catch_if(_is_espipe, switch)
            )

        return suspend(go)

    def stat(self) -> Effect[FileInfo, PlatformError]:
        return self._run("stat", lambda fd: file_info(os.fstat(fd)))

    def seek(self, offset: int, whence: SeekMode = "start") -> Effect[int, PlatformError]:
        def go() -> Effect[int, PlatformError]:
            position = offset if whence == "start" else self._position + offset
            if position < 0:
                return fail(
                    bad_argument(
                        module="FileSystem",
                        method="seek",
                        description="Cannot seek before the start of the file",
                    )
                )
            self._position = position
            return succeed(position)

        return suspend(go)

    def sync(self) -> Effect[None, PlatformError]:
        return self._run("sync", os.fsync)

    def read(
        self, buffer: bytearray | memoryview, *, position: int | None = None
    ) -> Effect[int, PlatformError]:
        def go() -> Effect[int, PlatformError]:
            explicit = position
            if explicit is not None:
                if explicit < 0:
                    return _before_start("read")
                return self._run("read", lambda fd: _read_into(fd, buffer, explicit))
            return self._at_cursor("read", lambda fd, start: _read_into(fd, buffer, start), _itself)

        return suspend(go)

    def read_alloc(
        self, size: int, *, position: int | None = None
    ) -> Effect[bytes | None, PlatformError]:
        def go() -> Effect[bytes | None, PlatformError]:
            if size < 0:
                return fail(
                    bad_argument(
                        module="FileSystem",
                        method="read_alloc",
                        description="size must be a non-negative integer",
                    )
                )
            if position is not None and position < 0:
                return _before_start("read_alloc")
            found = (
                self._at_cursor("read_alloc", lambda fd, start: _read(fd, size, start), len)
                if position is None
                else self._run("read_alloc", lambda fd: _read(fd, size, position))
            )
            return found.map(lambda data: data or None)

        return suspend(go)

    def truncate(self, length: int = 0) -> Effect[None, PlatformError]:
        def clamp(_: None) -> None:
            if not self._append and self._position > length:
                self._position = length

        return self._run("truncate", lambda fd: os.ftruncate(fd, length)).map(clamp)

    def write(self, data: bytes) -> Effect[int, PlatformError]:
        return self._write_once("write", data)

    def write_all(self, data: bytes) -> Effect[None, PlatformError]:
        if not data:
            return void
        # The rest is written outside ``_write_once``, so its retry repeats only the part
        # that failed.
        return self._write_once("write_all", data).flat_map(
            lambda written: self._rest(data, written)
        )

    def _rest(self, data: bytes, written: int) -> Effect[None, PlatformError]:
        if written == 0:
            return fail(
                system_error(
                    "WriteZero",
                    module="FileSystem",
                    method="write_all",
                    path_or_descriptor=self._number,
                    description="write returned 0 bytes written",
                )
            )
        return void if written >= len(data) else self.write_all(data[written:])

    def _write_once(self, method: str, data: bytes) -> Effect[int, PlatformError]:
        if self._append:
            return self._run(method, lambda fd: os.write(fd, data))
        return self._at_cursor(method, lambda fd, start: _write(fd, data, start), _itself)
