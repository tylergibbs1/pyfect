"""An interrupted ``Stdio.stdin`` read loses no input.

The thread an interrupt abandons still takes the next chunk. That chunk was dropped, so the
next reader waited for input that had already arrived. Effect keeps it: Node's ``process.stdin``
buffers what nobody has read. Its own test (``oracle/test_stdio.py``) doesn't cover this: its
reads before the interrupted one finish, and nothing reads after it. Now a read whose pull is
interrupted keeps its result for the next pull of the same ``sys.stdin``.
"""

from __future__ import annotations

import asyncio
import gc
import os
import queue
import subprocess
import sys
import textwrap
import threading
import weakref
from collections.abc import Generator
from typing import Any

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

import pyfect as fx
from pyfect import _blocking_pool, stdio
from pyfect._blocking_pool import BlockingPool
from pyfect.platform_error import PlatformError

_WAIT = 5.0


class _Input:
    """Standard input whose reads give what the test puts in, in order."""

    def __init__(self) -> None:
        self.items: queue.Queue[bytes | BaseException] = queue.Queue()
        self.reads = 0

    def _next(self) -> bytes:
        self.reads += 1
        item = self.items.get()
        if isinstance(item, BaseException):
            raise item
        return item

    @property
    def buffer(self) -> Any:
        return self

    def read1(self, size: int) -> bytes:
        return self._next()


class _Unhashable(_Input):
    """Nor can it be compared by value."""

    __hash__ = None  # type: ignore[assignment]

    def __eq__(self, other: object) -> bool:
        raise AssertionError("compared by value")


class _Text:
    """No ``buffer``, as an ``io.StringIO`` has none, and no weak references."""

    __slots__ = ("items", "reads")

    def __init__(self) -> None:
        self.items: queue.Queue[bytes | BaseException] = queue.Queue()
        self.reads = 0

    def readline(self) -> str:
        self.reads += 1
        item = self.items.get()
        assert isinstance(item, bytes)
        return item.decode()


type _Source = _Input | _Text
type _Items = queue.Queue[bytes | BaseException]


@pytest.fixture
def inputs() -> Generator[list[_Items]]:
    """What each input a test made reads from (not the input, which a test may check is
    freed): when the test ends, every read still waiting gets the end of input."""
    made: list[_Items] = []
    yield made
    for items in made:
        for _ in range(8):
            items.put(b"")


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> BlockingPool:
    """A pool of one thread for this test alone."""
    own = BlockingPool(max_workers=1, idle="100 millis", name="test-stdin")
    monkeypatch.setattr(_blocking_pool._Shared, "pool", own)  # pyright: ignore[reportPrivateUsage]
    return own


def _use(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items], source: _Source | None = None
) -> _Source:
    made = _Input() if source is None else source
    inputs.append(made.items)
    monkeypatch.setattr("sys.stdin", made)
    return made


_PULL = stdio.live.stdin.take(1).run_collect()


def _interrupt_a_pull() -> None:
    """Start a pull, up to its wait for the read, and interrupt it."""

    @fx.gen
    def program():
        fiber = yield from _PULL.fork(start_immediately=True)
        yield from fiber.interrupt()

    fx.run_blocking(program)


def _pull() -> list[bytes]:
    return list(fx.run_blocking(_PULL.timeout(fx.duration.seconds(_WAIT)).or_die()))


def _settle(pool: BlockingPool) -> None:
    """Wait for the pool's one thread to finish the read it was given and report it."""
    pool.submit(lambda: None).result(_WAIT)


def test_input_after_an_interrupted_read_goes_to_the_next_reader(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items]
) -> None:
    source = _use(monkeypatch, inputs)
    _interrupt_a_pull()
    source.items.put(b"x")
    assert _pull() == [b"x"]
    assert source.reads == 1


def test_a_chunk_read_while_nobody_waits_is_kept(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items], pool: BlockingPool
) -> None:
    source = _use(monkeypatch, inputs)
    _interrupt_a_pull()
    source.items.put(b"x")
    _settle(pool)
    source.items.put(b"y")
    assert (_pull(), _pull()) == ([b"x"], [b"y"])


def test_repeatedly_interrupted_reads_use_one_thread_and_leave_no_waiters(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items]
) -> None:
    own = BlockingPool(max_workers=4, idle="100 millis", name="test-stdin")
    monkeypatch.setattr(_blocking_pool._Shared, "pool", own)  # pyright: ignore[reportPrivateUsage]
    source = _use(monkeypatch, inputs)
    for _ in range(4):
        _interrupt_a_pull()
    assert own.threads == 1
    reads = stdio._Shared.reads  # pyright: ignore[reportPrivateUsage]
    assert [read.waiting for read in reads if read.source is source] == [[]]
    source.items.put(b"x")
    assert _pull() == [b"x"]
    assert source.reads == 1


def test_a_read_interrupted_while_queued_still_runs_once_and_is_kept(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items], pool: BlockingPool
) -> None:
    source = _use(monkeypatch, inputs)
    busy, release = threading.Event(), threading.Event()

    def occupy() -> None:
        busy.set()
        release.wait(_WAIT)

    pool.submit(occupy)
    try:
        assert busy.wait(_WAIT)
        _interrupt_a_pull()
        assert source.reads == 0
        source.items.put(b"x")
    finally:
        release.set()
    assert _pull() == [b"x"]
    assert source.reads == 1


def test_the_end_of_input_is_kept_for_one_pull(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items], pool: BlockingPool
) -> None:
    source = _use(monkeypatch, inputs)
    _interrupt_a_pull()
    source.items.put(b"")
    _settle(pool)
    assert _pull() == []
    assert source.reads == 1
    source.items.put(b"more")  # a terminal's input goes on after Ctrl-D
    assert _pull() == [b"more"]


@pytest.mark.parametrize("raised", [OSError("gone"), SystemExit(3)], ids=["error", "base"])
def test_a_failed_read_is_kept_for_one_pull(
    raised: BaseException,
    monkeypatch: pytest.MonkeyPatch,
    inputs: list[_Items],
    pool: BlockingPool,
) -> None:
    source = _use(monkeypatch, inputs)
    _interrupt_a_pull()
    source.items.put(raised)
    _settle(pool)
    exit_ = fx.run_blocking_exit(_PULL.timeout(fx.duration.seconds(_WAIT)))
    assert isinstance(exit_, fx.Failure)
    if isinstance(raised, Exception):
        error = exit_.cause.squash()
        assert isinstance(error, PlatformError)
        assert error.cause is raised
    else:
        assert list(exit_.cause.defects) == [raised]
    source.items.put(b"next")
    assert _pull() == [b"next"]
    assert source.reads == 2


@pytest.mark.parametrize("kind", [_Input, _Unhashable, _Text])
def test_each_stdin_object_keeps_its_own_read(
    kind: type[_Input | _Text],
    monkeypatch: pytest.MonkeyPatch,
    inputs: list[_Items],
) -> None:
    own = BlockingPool(max_workers=2, idle="100 millis", name="test-stdin")
    monkeypatch.setattr(_blocking_pool._Shared, "pool", own)  # pyright: ignore[reportPrivateUsage]
    old = _use(monkeypatch, inputs, kind())
    _interrupt_a_pull()
    new = _use(monkeypatch, inputs, kind())
    new.items.put(b"new")
    assert _pull() == [b"new"]
    old.items.put(b"old")
    monkeypatch.setattr("sys.stdin", old)
    assert _pull() == [b"old"]
    assert (old.reads, new.reads) == (1, 1)


@pytest.mark.parametrize(
    "item",
    [b"x", b"", OSError("gone"), SystemExit(3)],
    ids=["chunk", "end", "error", "base"],
)
def test_a_replaced_stdin_is_freed_once_its_read_is_claimed(
    item: bytes | BaseException,
    monkeypatch: pytest.MonkeyPatch,
    inputs: list[_Items],
    pool: BlockingPool,
) -> None:
    def claimed() -> weakref.ref[_Input]:
        source = _Input()
        inputs.append(source.items)
        # Its own patch, as ``monkeypatch`` would keep the input to put it back.
        with monkeypatch.context() as replaced:
            replaced.setattr("sys.stdin", source)
            _interrupt_a_pull()
            source.items.put(item)
            _settle(pool)
            fx.run_blocking_exit(_PULL.timeout(fx.duration.seconds(_WAIT)))
        return weakref.ref(source)

    old = claimed()
    if isinstance(item, BaseException):
        item.__traceback__ = None  # the test's own reference to the error
    _settle(pool)
    gc.collect()
    assert old() is None


def test_a_pull_that_joins_a_finished_unclaimed_read_tries_again_at_once(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items], pool: BlockingPool
) -> None:
    """The read finished after the pull found nothing to claim, so nothing will wake it."""
    source: Any = _use(monkeypatch, inputs)
    source.items.put(b"x")
    wait = stdio._wait_for_read(source)  # pyright: ignore[reportPrivateUsage]
    fx.run_blocking(wait)
    _settle(pool)
    joined = wait.timeout(fx.duration.seconds(_WAIT))
    assert isinstance(fx.run_blocking_exit(joined), fx.Success)
    assert _pull() == [b"x"]
    assert source.reads == 1


def test_readers_at_once_each_get_their_own_chunks_and_the_end(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items]
) -> None:
    source = _use(monkeypatch, inputs)
    chunks = [bytes([n]) for n in range(1, 7)]
    for item in (*chunks, b"", b""):
        source.items.put(item)
    read_all = stdio.live.stdin.run_collect()
    both = fx.all([read_all, read_all], concurrency="unbounded")
    first, second = fx.run_blocking(both.timeout(fx.duration.seconds(_WAIT)).or_die())
    assert sorted([*first, *second]) == chunks
    assert source.reads == len(chunks) + 2


def test_readers_in_several_runs_each_get_their_own_chunks_and_the_end(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items]
) -> None:
    source = _use(monkeypatch, inputs)
    chunks = [n.to_bytes(2) for n in range(1, 201)]
    for item in (*chunks, *[b""] * 4):
        source.items.put(item)
    got: queue.Queue[list[bytes]] = queue.Queue()
    start = threading.Barrier(4, timeout=_WAIT)

    def read() -> None:
        start.wait()
        everything = stdio.live.stdin.run_collect().timeout(fx.duration.seconds(_WAIT))
        got.put(list(fx.run_blocking(everything.or_die())))

    threads = [threading.Thread(target=read, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    parts = [got.get(timeout=2 * _WAIT) for _ in threads]
    for thread in threads:
        thread.join(_WAIT)
    assert sorted(chunk for part in parts for chunk in part) == chunks


def test_a_run_whose_loop_closed_does_not_keep_another_runs_reader_waiting(
    monkeypatch: pytest.MonkeyPatch, inputs: list[_Items]
) -> None:
    """The closed run's reader waits first. Waking it raises ``LoopClosedError``, and it can
    never take the chunk: the other run's reader must still be woken and get it."""
    source = _use(monkeypatch, inputs)
    loop = asyncio.new_event_loop()

    async def park() -> fx.Fiber[Any, Any]:
        return fx.run_fork(_PULL)

    abandoned = loop.run_until_complete(park())
    loop.close()

    @fx.gen
    def other():
        fiber = yield from _PULL.fork(start_immediately=True)
        source.items.put(b"x")
        return (yield from fiber.join())

    assert list(fx.run_blocking(other.timeout("5 seconds").or_die())) == [b"x"]
    assert abandoned.poll_unsafe() is None
    assert source.reads == 1


_CHILD = textwrap.dedent(
    """
    import sys
    import pyfect as fx
    from pyfect import stdio

    @fx.gen
    def program():
        io = yield from stdio.Stdio()
        yield from io.stdin.run_drain().timeout_option("50 millis")
        yield from fx.sync(lambda: (sys.stdout.write("i"), sys.stdout.flush()))
        if sys.argv[1] == "read":
            yield from io.stdin.take(1).run(io.stdout())

    fx.run_blocking(program.pipe(fx.provide(stdio.layer)))
    """
)


@pytest.mark.parametrize(("then", "sent", "out"), [("read", b"x", b"ix"), ("exit", b"", b"i")])
def test_a_process_reads_on_or_exits_after_an_interrupted_read_of_an_open_pipe(
    then: str, sent: bytes, out: bytes
) -> None:
    with subprocess.Popen(
        [sys.executable, "-c", _CHILD, then], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as child:
        assert child.stdin is not None
        assert child.stdout is not None
        stop = threading.Timer(SUBPROCESS_TIMEOUT, child.kill)
        stop.start()
        try:
            written = child.stdout.read(1)
            child.stdin.write(sent)
            child.stdin.flush()
            written += child.stdout.read()  # the pipe stays open: the program ends by itself
            assert (child.wait(), written) == (0, out)
        finally:
            stop.cancel()
            child.kill()


_FORKING = textwrap.dedent(
    """
    import os, signal, sys, threading
    import pyfect as fx
    from pyfect import stdio

    PARENT = os.getpid()


    class Input:
        # Gives each process its own chunk. The child uses none of its locks.

        def __init__(self):
            self.started = threading.Event()
            self.go = threading.Event()

        def readline(self):
            if os.getpid() != PARENT:
                return "child"
            self.started.set()
            self.go.wait()
            return "parent"


    pull = stdio.live.stdin.take(1).run_collect()
    source = sys.stdin = Input()
    if sys.argv[1] == "pending":

        @fx.gen
        def interrupted():
            fiber = yield from pull.fork(start_immediately=True)
            yield from fiber.interrupt()

        fx.run_blocking(interrupted)
        source.started.wait()
    else:
        source.go.set()
        fx.run_blocking(stdio._wait_for_read(source))  # the read finished, and nobody claimed it

    child = os.fork()
    if child == 0:
        status = 3
        try:
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.alarm(10)
            status = 0 if list(fx.run_blocking(pull)) == [b"child"] else 2
        finally:
            os._exit(status)
    _, waited = os.waitpid(child, 0)
    source.go.set()
    print(os.waitstatus_to_exitcode(waited), list(fx.run_blocking(pull)))
    """
)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.parametrize("read", ["pending", "finished"])
def test_a_forked_child_neither_waits_for_the_parents_read_nor_gets_its_chunk(read: str) -> None:
    """The program forks, not pytest. Its child ends itself: by its alarm (status -14) if it
    waits for the parent's read, with 2 if it gets the parent's chunk."""
    ran = subprocess.run(
        [sys.executable, "-c", _FORKING, read],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT,
        check=False,
    )
    assert (ran.returncode, ran.stdout) == (0, "0 [b'parent']\n"), ran.stderr
