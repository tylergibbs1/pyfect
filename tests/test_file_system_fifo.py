"""(pyfect) ``File`` reads and writes at the cursor on files that can't seek.

``pread`` and ``pwrite`` fail with ``ESPIPE`` on a FIFO. The first at the cursor is tried again
as a plain ``read`` or ``write``, and the handle's later ones are plain from then on (Effect's
``atCursor``; Effect's own tests are ported in ``tests/oracle/test_file_system.py``)."""

from __future__ import annotations

import errno
import os
import sys
import threading
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, Literal

import pytest
from _fifo import Fifo, open_fifo
from _os_calls import OsCalls

import pyfect as fx
from pyfect import file_system, stream, testing
from pyfect.file_system import File, FileSystem
from pyfect.platform_error import PlatformError
from pyfect.testing import Services

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFOs")

fs_layer = testing.layer_fixture(file_system.layer)

_WAIT = 10.0
"""Ends a wait for another thread that would never come; no test's outcome depends on it
otherwise."""

type Read = Literal["read", "read_alloc"]
type Write = Literal["write", "write_all"]

each_read = pytest.mark.parametrize("method", ["read", "read_alloc"])
each_write = pytest.mark.parametrize("method", ["write", "write_all"])


@pytest.fixture
def fifo(tmp_path: Path) -> Generator[Fifo]:
    with open_fifo(str(tmp_path / "fifo")) as made:
        yield made


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> OsCalls:
    return OsCalls(monkeypatch)


def _read(
    file: File, method: Read, size: int, position: int | None = None
) -> fx.Effect[bytes, PlatformError]:
    """Up to ``size`` bytes, none at the end of the file, by either method."""
    if method == "read_alloc":
        return file.read_alloc(size, position=position).map(lambda data: data or b"")
    buffer = bytearray(size)
    return file.read(buffer, position=position).map(lambda count: bytes(buffer[:count]))


def _write(file: File, method: Write, data: bytes) -> fx.Effect[object, PlatformError]:
    return file.write(data) if method == "write" else file.write_all(data)


def _waited(event: threading.Event) -> fx.Effect[bool]:
    return fx.blocking(lambda: event.wait(_WAIT))


@each_read
@testing.effect
def test_reads_go_on_in_order_to_the_end_after_one_positional_attempt(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls, method: Read
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path)
    calls.watch(file)
    fifo.feed(b"hello world")

    assert (yield from _read(file, method, 5)) == b"hello"
    assert (yield from _read(file, method, 3)) == b" wo"
    # A short read: what is there, without waiting for more.
    assert (yield from _read(file, method, 100)) == b"rld"
    fifo.end_writes()
    assert (yield from _read(file, method, 5)) == b""
    assert (yield from _read(file, method, 5)) == b""

    assert calls.names() == ["pread", "read", "read", "read", "read", "read"]


@each_write
@testing.effect
def test_writes_go_on_in_order_after_one_positional_attempt(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls, method: Write
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="w")
    calls.watch(file)

    yield from _write(file, method, b"one ")
    yield from _write(file, method, b"two ")
    yield from _write(file, method, b"three")

    assert fifo.drain() == b"one two three"
    assert calls.names() == ["pwrite", "write", "write", "write"]


@testing.effect
def test_a_read_makes_later_writes_sequential_too(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="r+")
    calls.watch(file)
    fifo.feed(b"in")

    assert (yield from file.read_alloc(2)) == b"in"
    yield from file.write_all(b"out")

    assert fifo.drain() == b"out"
    assert calls.names() == ["pread", "read", "write"]


@testing.effect
def test_write_all_goes_on_after_a_short_sequential_write(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="w")
    calls.watch(file)

    def short(real: Callable[..., Any], fd: int, data: bytes) -> Any:
        return real(fd, data[:2])

    calls.next("write", short)

    yield from file.write_all(b"abcdef")

    assert fifo.drain() == b"abcdef"
    assert calls.names() == ["pwrite", "write", "write"]


@testing.effect
def test_write_all_sends_more_than_the_fifo_holds_once_and_in_order(
    fs_layer: Services[FileSystem], fifo: Fifo
):
    fs = yield from FileSystem()
    data = b"".join(number.to_bytes(4) for number in range(1 << 18))
    writing = fx.scoped(fs.open(fifo.path, flag="w").flat_map(lambda file: file.write_all(data)))
    chunks, _ = yield from fx.all(
        fs.stream(fifo.path, bytes_to_read=len(data)).run_collect(), writing, concurrency=2
    )
    assert b"".join(chunks) == data
    assert fifo.drain() == b""


@each_read
@testing.effect
def test_an_explicit_position_still_fails_and_never_switches_the_handle(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls, method: Read
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path)
    calls.watch(file)
    fifo.feed(b"data")

    for rest in (b"da", b"ta"):
        error = yield from _read(file, method, 1, position=0).flip()
        assert isinstance(error.cause, OSError) and error.cause.errno == errno.ESPIPE
        assert error.reason.method == method
        assert (yield from _read(file, method, 2)) == rest

    # Only the first read at the cursor was tried at a position.
    assert calls.names() == ["pread", "pread", "read", "pread", "read"]


@pytest.mark.parametrize("code", [errno.EIO, errno.EINVAL, errno.ENXIO])
@pytest.mark.parametrize("method", ["read", "read_alloc", "write", "write_all"])
@testing.effect
def test_any_other_error_comes_through_and_never_switches_the_handle(
    fs_layer: Services[FileSystem],
    tmp_path: Path,
    calls: OsCalls,
    method: Literal["read", "read_alloc", "write", "write_all"],
    code: int,
):
    path = tmp_path / "file"
    path.write_bytes(b"abcdef")
    fs = yield from FileSystem()
    file = yield from fs.open(str(path), flag="r+")
    calls.watch(file)
    failure = OSError(code, os.strerror(code))
    reads = method in {"read", "read_alloc"}
    name = "pread" if reads else "pwrite"
    calls.next(name, _raising(failure))

    def attempt() -> fx.Effect[object, PlatformError]:
        match method:
            case "read" | "read_alloc":
                return _read(file, method, 2)
            case "write" | "write_all":
                return _write(file, method, b"XY")

    error = yield from attempt().flip()
    assert error.cause is failure
    yield from attempt()

    assert calls.made == [(name, 0), (name, 0)]
    assert path.read_bytes() == (b"abcdef" if reads else b"XYcdef")


@testing.effect
def test_a_regular_file_is_only_read_and_written_at_positions(
    fs_layer: Services[FileSystem], tmp_path: Path, calls: OsCalls
):
    fs = yield from FileSystem()
    file = yield from fs.open(str(tmp_path / "file"), flag="w+")
    calls.watch(file)

    yield from file.write(b"abc")
    yield from file.write_all(b"def")
    yield from file.seek(1)
    assert (yield from _read(file, "read", 2)) == b"bc"
    assert (yield from _read(file, "read_alloc", 9)) == b"def"
    assert (yield from _read(file, "read_alloc", 9)) == b""

    assert calls.made == [("pwrite", 0), ("pwrite", 3), ("pread", 1), ("pread", 3), ("pread", 6)]


@testing.effect
def test_append_mode_writes_to_a_fifo_plainly_and_reads_switch_it(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="a+")
    calls.watch(file)

    yield from file.write(b"ab")
    yield from file.write_all(b"cd")
    assert calls.names() == ["write", "write"]
    # This handle is also a writer, so it reads only what was just written.
    assert (yield from file.read_alloc(3)) == b"abc"
    assert (yield from file.read_alloc(1)) == b"d"
    assert calls.names() == ["write", "write", "pread", "read", "read"]


@testing.effect
def test_seek_only_moves_the_kept_cursor_once_a_handle_is_sequential(
    fs_layer: Services[FileSystem], fifo: Fifo
):
    """Effect's sequential reads and writes neither use the cursor nor advance it."""
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path)
    fifo.feed(b"abcdef")

    assert (yield from file.read_alloc(2)) == b"ab"
    assert (yield from file.seek(0, "current")) == 0
    assert (yield from file.seek(5)) == 5
    assert (yield from file.read_alloc(2)) == b"cd"
    assert (yield from file.seek(0, "current")) == 5


@testing.effect
def test_stat_and_truncate_leave_a_fifos_handle_usable(fs_layer: Services[FileSystem], fifo: Fifo):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="w")

    assert (yield from file.stat()).type == "FIFO"
    yield from file.truncate().result()  # macOS allows it; Linux documents EINVAL
    yield from file.write_all(b"data")
    assert fifo.drain() == b"data"


@testing.effect
def test_stream_reads_a_fifo_from_its_next_byte_whatever_the_offset(
    fs_layer: Services[FileSystem], fifo: Fifo
):
    """Effect's ``stream`` moves the cursor to ``offset``, which a sequential read ignores."""
    fs = yield from FileSystem()
    fifo.feed(b"abcdef")
    reading = fs.stream(fifo.path, offset=3, bytes_to_read=4, chunk_size=2)

    assert (yield from reading.run_collect()) == [b"ab", b"cd"]
    assert fifo.drain() == b"ef"


@testing.effect
def test_sink_writes_a_fifo_in_order(fs_layer: Services[FileSystem], fifo: Fifo):
    fs = yield from FileSystem()
    yield from stream.make(b"one ", b"two ", b"three").run(fs.sink(fifo.path))
    assert fifo.drain() == b"one two three"


@testing.effect
def test_empty_reads_and_writes_leave_a_fifos_bytes_alone(
    fs_layer: Services[FileSystem], fifo: Fifo
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path, flag="r+")
    fifo.feed(b"ab")

    # Before and after the first real read makes the handle sequential.
    for byte in (b"a", b"b"):
        assert (yield from file.read(bytearray())) == 0
        assert (yield from file.read_alloc(0)) is None
        assert (yield from file.write(b"")) == 0
        yield from file.write_all(b"")
        assert (yield from file.read_alloc(1)) == byte
    assert fifo.drain() == b""


@testing.effect
def test_two_reads_that_both_meet_espipe_each_read_once(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    fs = yield from FileSystem()
    file = yield from fs.open(fifo.path)
    calls.watch(file)
    fifo.feed(b"abc")
    both = threading.Barrier(2)

    def together(real: Callable[..., Any], *args: Any) -> Any:
        both.wait(_WAIT)  # neither fails before both have tried
        return real(*args)

    calls.next("pread", together)
    calls.next("pread", together)

    found = yield from fx.all(file.read_alloc(1), file.read_alloc(1), concurrency=2)
    assert sorted(data or b"" for data in found) == [b"a", b"b"]
    assert (yield from file.read_alloc(1)) == b"c"
    assert sorted(calls.names()) == ["pread", "pread", "read", "read", "read"]


@testing.effect
def test_an_interrupt_before_the_retry_leaves_the_bytes_in_the_fifo(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    """The retry is a step of its own: work abandoned at its positional attempt reads nothing."""
    fs = yield from FileSystem()
    fifo.feed(b"data")
    trying, go_on = threading.Event(), threading.Event()

    def held(real: Callable[..., Any], *args: Any) -> Any:
        trying.set()
        go_on.wait(_WAIT)
        return real(*args)

    calls.next("pread", held)

    @fx.fn
    def abandoned() -> Generator[fx.Effect[Any, Any, Any], Any]:
        file = yield from fs.open(fifo.path)
        calls.watch(file)
        fiber = yield from file.read_alloc(4).fork()
        assert (yield from _waited(trying))
        yield from fiber.interrupt()

    try:
        yield from fx.scoped(abandoned())
        assert not calls.closed.is_set()  # the abandoned attempt still holds the descriptor
    finally:
        go_on.set()
    # It closes only once that work is over, so nothing is read after this.
    assert (yield from _waited(calls.closed))
    assert calls.names() == ["pread"]
    assert fifo.drain() == b"data"


@testing.effect
def test_an_interrupt_does_not_wait_for_a_blocked_sequential_read(
    fs_layer: Services[FileSystem], fifo: Fifo, calls: OsCalls
):
    """As in Effect, the read itself goes on, and the descriptor closes once it ends."""
    fs = yield from FileSystem()
    reached = threading.Event()

    def noted(real: Callable[..., Any], *args: Any) -> Any:
        reached.set()
        return real(*args)

    calls.next("read", noted)

    @fx.fn
    def abandoned() -> Generator[fx.Effect[Any, Any, Any], Any]:
        file = yield from fs.open(fifo.path)
        calls.watch(file)
        # Also set when the read ends by itself, so a failed one is not waited for.
        fiber = yield from file.read_alloc(4).ensuring(fx.sync(reached.set)).fork()
        assert (yield from _waited(reached))
        assert calls.names() == ["pread", "read"]
        yield from fiber.interrupt()

    yield from fx.scoped(abandoned())
    assert not calls.closed.is_set()
    fifo.end_writes()  # ends the blocked read
    assert (yield from _waited(calls.closed))


def _raising(error: OSError) -> Callable[..., Any]:
    def fail(_real: Callable[..., Any], *_args: Any) -> Any:
        raise error

    return fail
