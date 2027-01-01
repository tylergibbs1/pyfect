"""On a free-threaded build nothing reads another thread's frames (``pyfect._frames``): not the
``PYFECT_WARN_BLOCKING`` watchdog, which says at import that it is not available, and not the
suite's own checks, whose reports say what they leave out.

Flakes-nightly run 46113196621 segfaulted on 3.14.10t as the stall watchdog read ``f_back``.
Each child here takes itself for a free-threaded build, so these run on every build, and ends
the process if anything calls ``sys._current_frames()``: raising there could go unseen, on a
watchdog's thread."""

# pyright: reportPrivateUsage=false

import contextlib
import gc
import subprocess
import sys
import textwrap
import threading
import weakref
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import _leaked_threads
import _stalls
import pytest
from _stalls import _NO_SAMPLES
from _subprocess import SUBPROCESS_TIMEOUT

from pyfect import _blocking_watchdog
from pyfect._frames import current_frames, free_threaded

_READ_FRAMES = 70

_FREE_THREADED = f"""
import os
import sys
import sysconfig

_config_var = sysconfig.get_config_var
sysconfig.get_config_var = lambda name: 1 if name == "Py_GIL_DISABLED" else _config_var(name)


def _refused():
    os.write(2, b"read another thread's frames")
    os._exit({_READ_FRAMES})


sys._current_frames = _refused
"""


def _run(
    source: str, *args: str, blocking: str | None = "100 millis"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args, "-c", _FREE_THREADED + textwrap.dedent(source)],
        env={"PATH": ""} | ({} if blocking is None else {"PYFECT_WARN_BLOCKING": blocking}),
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT,
        check=False,
    )


def test_the_child_sees_a_read_of_every_threads_frames():
    assert _run("sys._current_frames()").returncode == _READ_FRAMES


def test_the_helper_has_no_frames():
    result = _run("from pyfect._frames import current_frames\nwith current_frames() as f: print(f)")
    assert (result.returncode, result.stdout) == (0, "None\n"), result.stderr


@pytest.mark.parametrize("args", [(), ("-W", "error")])
def test_a_threshold_prints_one_line_and_starts_no_thread(args: tuple[str, ...]):
    result = _run("import threading, pyfect; print(threading.active_count())", *args)
    assert (result.returncode, result.stdout) == (0, "1\n"), result.stderr
    assert result.stderr.count("\n") == 1
    assert "PYFECT_WARN_BLOCKING is not available on free-threaded Python" in result.stderr
    assert "standard (GIL) build" in result.stderr


def test_a_process_with_no_stderr_still_imports_pyfect():
    result = _run("sys.stderr = None; import pyfect; print('imported')")
    assert (result.returncode, result.stdout) == (0, "imported\n")


@pytest.mark.parametrize("value", ["soon", "-5", "1"])
def test_a_typo_still_fails_the_import(value: str):
    result = _run("import pyfect", blocking=value)
    assert result.returncode == 1
    assert "ValueError: PYFECT_WARN_BLOCKING" in result.stderr


@pytest.mark.parametrize("value", [None, "", "0", "0 millis"])
def test_off_it_says_nothing(value: str | None):
    result = _run("import pyfect", blocking=value)
    assert (result.returncode, result.stderr) == (0, "")


def test_a_blocking_step_runs_with_no_warning_and_no_frame_read():
    source = """
        import time
        import pyfect as fx
        print(fx.run_blocking(fx.sync(lambda: time.sleep(0.4)).as_("done")))
        """
    result = _run(source, blocking="10 millis")
    assert (result.returncode, result.stdout) == (0, "done\n"), result.stderr
    assert "BlockingStepWarning" not in result.stderr


def _inner(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, plugin: str, test: str
) -> str:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(fake_free_threaded=_FREE_THREADED, test_inner=textwrap.dedent(test))
    pytester.makeini("[pytest]\nstall_threshold = 0.2\n")
    pytester.syspathinsert()
    result = pytester.runpytest_subprocess(
        "-p", "fake_free_threaded", "-p", plugin, "test_inner.py", timeout=SUBPROCESS_TIMEOUT
    )
    assert result.ret == pytest.ExitCode.TESTS_FAILED, result.stdout.str() + result.stderr.str()
    return " ".join(result.stdout.str().split())


_HOST = """
import os
import subprocess

def the_host(stalls):
    if stalls:
        script = f"kill -STOP {os.getpid()}; sleep 0.5; kill -CONT {os.getpid()}"
        subprocess.run(["sh", "-c", script], check=True)
"""
"""A busy host freezes a test's process now and then; here it does so when told to."""


@pytest.mark.parametrize("stalls", [False, True])
def test_a_timeout_says_that_the_stall_watchdog_has_no_samples(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, stalls: bool
):
    pytester.makepyfile(host=_HOST)
    test = f"""
        import time
        import pyfect as fx
        from host import the_host

        def test_times_out():
            the_host(stalls={stalls})
            fx.run_blocking(fx.sync(lambda: time.sleep(1)))
            raise TimeoutError
        """
    out = _inner(pytester, monkeypatch, "_stalls", test)
    assert "process stalled" in out or not stalls, out
    assert _NO_SAMPLES in out
    assert "no sample of the test thread" not in out


@pytest.mark.parametrize("stalls", [False, True])
def test_a_test_past_its_limit_says_that_steps_were_not_checked(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, stalls: bool
):
    pytester.makepyfile(host=_HOST)
    test = f"""
        import time
        import pyfect as fx
        from host import the_host
        from pyfect import testing

        @testing.effect(timeout="300 millis")
        def test_blocks():
            the_host(stalls={stalls})
            yield from fx.sync(lambda: time.sleep(1))
        """
    out = _inner(pytester, monkeypatch, "_stalls", test)
    assert "process stalled" in out or not stalls, out
    assert "finished, but blocked past its 0.3 s limit" in out, out
    assert _NO_SAMPLES in out
    assert "every step ran under the stall threshold" not in out


def test_a_leaked_thread_is_named_without_its_frames(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    test = """
        import threading
        import pyfect as fx

        def test_leaves_a_thread():
            fx.run_blocking(fx.blocking(lambda: None))  # an idle pool worker is no leak
            threading.Thread(target=threading.Event().wait, name="left", daemon=True).start()
        """
    out = _inner(pytester, monkeypatch, "_leaked_threads", test)
    assert "left thread 'left' running past its file: its frames are not available" in out
    assert "thread 'pyfect-" not in out


class _Held:
    pass


_READERS: dict[str, Callable[[threading.Thread], object]] = {
    "stalls": lambda _: _stalls._current_threads(),
    "blocking_watchdog": lambda thread: _blocking_watchdog._running(
        thread.ident or -1, sys._getframe()
    ),
    "leaked_threads": _leaked_threads._running,
}


@pytest.mark.parametrize("reader", _READERS)
def test_reading_the_frames_keeps_no_threads_values_alive(reader: str):
    """The frames have the reader's own among them: kept in a local they are a cycle, and
    hold what every thread's frames hold until the garbage collector runs."""
    ready, finish = threading.Event(), threading.Event()
    held: list[weakref.ref[_Held]] = []

    def hold():
        value = _Held()
        held.append(weakref.ref(value))
        ready.set()
        finish.wait()

    thread = threading.Thread(target=hold)
    thread.start()
    ready.wait()
    was_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        _READERS[reader](thread)
        finish.set()
        thread.join()
        assert held[0]() is None
    finally:
        finish.set()
        thread.join()
        if was_enabled:
            gc.enable()


def _raises(*_: object, **__: object) -> None:
    raise ZeroDivisionError


def _leftover_frames(call: Callable[[], object]) -> list[str]:
    """The functions whose frames ``call`` left to the garbage collector."""
    was_enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    gc.set_debug(gc.DEBUG_SAVEALL)
    try:
        with contextlib.suppress(ZeroDivisionError):
            call()
        gc.collect()
        return [o.f_code.co_name for o in gc.garbage if isinstance(o, FrameType)]
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        if was_enabled:
            gc.enable()


@pytest.mark.parametrize("on_new_thread", [False, True])
@pytest.mark.parametrize("raising", [False, True])
@pytest.mark.parametrize("reader", _READERS)
def test_a_reader_leaves_no_frame_to_the_garbage_collector(
    reader: str, raising: bool, on_new_thread: bool, monkeypatch: pytest.MonkeyPatch
):
    finish = threading.Event()
    other = threading.Thread(target=finish.wait, name="left")
    other.start()
    called: dict[str, tuple[object, str]] = {
        "stalls": (_stalls, "DumpedThread"),
        "blocking_watchdog": (_blocking_watchdog, "_step"),
        "leaked_threads": (_leaked_threads, "_parked"),
    }

    def read() -> None:
        _READERS[reader](other)

    if raising:
        monkeypatch.setattr(*called[reader], _raises)

    def on_thread():
        def body():
            with contextlib.suppress(ZeroDivisionError):
                read()

        thread = threading.Thread(target=body)
        thread.start()
        thread.join()

    try:
        assert _leftover_frames(on_thread if on_new_thread else read) == []
    finally:
        finish.set()
        other.join()


def _returns_early(seen: list[object]) -> None:
    with current_frames() as frames:
        seen.append(frames)
        return


def _raises_inside(seen: list[object]) -> None:
    with contextlib.suppress(ZeroDivisionError), current_frames() as frames:
        seen.append(frames)
        raise ZeroDivisionError


def _is_closed(seen: list[object]) -> None:
    def generator():
        with current_frames() as frames:
            seen.append(frames)
            yield

    suspended = generator()
    next(suspended)
    suspended.close()


@pytest.mark.parametrize("leave", [_returns_early, _raises_inside, _is_closed])
def test_the_frames_are_emptied_however_the_block_ends(leave: Callable[[list[object]], None]):
    seen: list[object] = []
    leave(seen)
    assert seen == [None if free_threaded() else {}]
