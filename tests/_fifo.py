"""A FIFO on which no open, read or write can block for good, even when a test fails.

Opening a FIFO waits for its other end, and ``FileSystem.open`` can't be interrupted meanwhile.
So a ``Fifo`` holds both ends open from the start, neither of which blocks: every open of it
returns at once. Closing them ends what is still blocked: a read meets the end of the file, a
write fails with ``EPIPE``. A handle open for both (``r+``, ``a+``) is its own other end, so a
test reads only what it knows is there through one.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager


class Fifo:
    def __init__(self, path: str, reader: int, writer: int) -> None:
        self.path = path
        self._reader = reader
        self._writer: int | None = writer

    def feed(self, data: bytes) -> None:
        """Put ``data``, less than the FIFO holds, in it."""
        assert self._writer is not None
        assert os.write(self._writer, data) == len(data)

    def drain(self) -> bytes:
        """Take what is in the FIFO now, up to 64 KiB."""
        try:
            return os.read(self._reader, 1 << 16)
        except BlockingIOError:
            return b""

    def end_writes(self) -> None:
        """Close the end held for writing: once the test's own writers close too, a read meets
        the end of the file."""
        if self._writer is not None:
            writer, self._writer = self._writer, None
            os.close(writer)

    def close(self) -> None:
        self.end_writes()
        os.close(self._reader)


@contextmanager
def open_fifo(path: str) -> Generator[Fifo]:
    """A new FIFO at ``path``, its held ends closed after the block."""
    os.mkfifo(path)
    reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        writer = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    except BaseException:
        os.close(reader)
        raise
    fifo = Fifo(path, reader, writer)
    try:
        yield fifo
    finally:
        fifo.close()
