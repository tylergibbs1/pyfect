"""Fail a test that runs longer than the ``test_timeout`` ini value (a hang).

A fiber parked forever (a lost wake-up, an uninterruptible wait) blocks
``run_blocking`` with no error. The alarm turns that into a failure with a
traceback that shows where the test was stuck.

The limit leaves out the time the test's thread waited for a CPU (Linux says how long): a
stuck test waits for something else, or spins, while one that only computes on a busy machine
may need twice the limit.

An event loop running when the alarm fires would swallow ``pytest.fail``:
asyncio runs callbacks catching every exception but ``KeyboardInterrupt`` and
``SystemExit``, and reports the rest to its exception handler, so a test
spinning in a callback (anyio's repeated cancels, say) would hang for good.
There the alarm raises ``_Hung``, a ``KeyboardInterrupt`` the loop lets
through, and this plugin turns it back into the failure, naming where the
test was stuck. A loop spends part of every turn in its own code, between
callbacks, so there the alarm looks again every ``_LOOK_EVERY`` seconds, up to
``_LOOKS`` times, and reports the first look that lands in a callback (or,
for a loop idle all along, the last). Until the test ends the alarm fires
again every ``_AGAIN`` seconds at most: an exception caught on its way out (a
loop's shutdown cancelling a task that waits through cancels) is raised
again, and a ``pytest.fail`` swallowed elsewhere becomes a ``_Hung``.
"""

import asyncio
import asyncio.events
import signal
import threading
import traceback
from collections.abc import Generator
from contextlib import contextmanager
from time import monotonic  # the real one, whatever a test puts in its place
from types import FrameType
from typing import Any

import pytest
from _cpu_times import cpu_times
from _native_stacks import capture, captured

_AGAIN = 1.0
"""Seconds at most between the alarm's raises, after the first."""
_LOOK_EVERY = 0.001
_LOOKS = 250
"""How often, and how many times, the alarm looks again for a running loop's callback."""
_CALLBACK_RUNNER = asyncio.events.Handle._run.__code__
"""The frame that calls every callback of a pure-Python asyncio loop."""


class _Hung(KeyboardInterrupt):
    """The alarm's failure where an event loop would swallow ``pytest.fail``."""

    def __init__(self, stuck: str) -> None:
        super().__init__(stuck)
        self.stuck = stuck


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini("test_timeout", "Seconds a test may run before it fails as hung.", default="60")


def _waited_for_a_cpu() -> float:
    """Seconds this thread was ready to run with no CPU free (0 where nothing says)."""
    thread = cpu_times([threading.current_thread()]).get(threading.get_ident())
    return 0.0 if thread is None else thread.waited


_suspended_for = 0.0


def _own_time() -> float:
    """A clock that stands still while this thread waits for a CPU or is ``suspended``."""
    return monotonic() - _waited_for_a_cpu() - _suspended_for


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _in_a_callback(frame: FrameType | None) -> bool:
    while frame is not None and frame.f_back is not None:
        if frame.f_back.f_code is _CALLBACK_RUNNER:
            return True
        frame = frame.f_back
    return False


def _where_stuck(
    test_file: str, frame: FrameType | None, loop: asyncio.AbstractEventLoop | None
) -> str:
    """The test thread's stack from the test's own frame, then each other task of a running loop
    where it awaits: in a loop, the thread itself is mostly between callbacks."""
    stack = traceback.extract_stack(frame)
    starts = [at for at, entry in enumerate(stack) if entry.filename == test_file]
    parts = ["".join(traceback.format_list(stack[starts[0] if starts else 0 :]))]
    tasks: set[asyncio.Task[Any]] = set()
    if loop is not None:
        current = asyncio.current_task(loop)
        tasks = {task for task in asyncio.all_tasks(loop) if task is not current}
    for task in tasks:
        frames = [(f, f.f_lineno) for f in task.get_stack()]
        awaits = "".join(traceback.format_list(traceback.StackSummary.extract(frames)))
        parts.append(f"task {task.get_name()} awaits in:\n{awaits}")
    return "\n".join(parts)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    seconds = float(item.config.getini("test_timeout"))
    hung = f"test hung: still running after {seconds:g}s"
    fired = False
    stuck: str | None = None
    """Where the first ``_Hung`` found the test; a later one may land in its cleanup."""
    looks_left: int | None = None
    began, waited_before = _own_time(), _waited_for_a_cpu()

    def on_alarm(signum: int, frame: FrameType | None) -> None:
        nonlocal fired, stuck, looks_left
        loop = _running_loop()
        if looks_left is None:
            left = began + seconds - _own_time()
            if left > seconds / 100:
                signal.setitimer(signal.ITIMER_REAL, left)
                return
            waited = _waited_for_a_cpu() - waited_before
            if waited > seconds / 100:
                note = f"the test also waited {waited:.1f} s for a CPU, which its limit leaves out"
                item.add_report_section("call", "time limit", note)
            capture(item)  # while the test is still stuck: the failure unwinds it
            looks_left = _LOOKS
        if loop is not None and stuck is None and looks_left and not _in_a_callback(frame):
            looks_left -= 1
            signal.setitimer(signal.ITIMER_REAL, _LOOK_EVERY)
            return
        signal.setitimer(signal.ITIMER_REAL, min(seconds, _AGAIN))
        if fired or loop is not None:
            fired = True
            stuck = stuck or _where_stuck(str(item.path), frame, loop)
            raise _Hung(stuck)
        fired = True
        pytest.fail(hung)

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return (yield)
    except _Hung as error:
        signal.setitimer(signal.ITIMER_REAL, 0)
        pytest.fail(f"{hung}; stuck in:\n{error.stuck}", pytrace=False)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@contextmanager
def suspended() -> Generator[None]:
    """The running test's alarm stopped, and given back what it had left after: for a shared
    server's start (``oracle/_shared_server.py``), which waits on its own deadline and fails
    with its own cause instead of as the first test that happened to ask for it. Off the main
    thread it does nothing: the alarm interrupts only the test on the main thread, which a
    start elsewhere is not part of (the docs snippets wait for one with ``_snippet_runs.Run``)."""
    global _suspended_for  # noqa: PLW0603
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    remaining, _ = signal.setitimer(signal.ITIMER_REAL, 0)
    began = _own_time()
    try:
        yield
    finally:
        _suspended_for += _own_time() - began
        if remaining:
            signal.setitimer(signal.ITIMER_REAL, remaining)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Adds the native stacks the alarm took while the test hung (``tests/_native_stacks.py``)."""
    report = yield
    stacks = captured(item)
    if call.when == "call" and stacks is not None:
        report.sections.append(("native stacks", stacks))
    return report
