"""On a free-threaded build nothing reads another thread's frames (``pyfect._frames``): not the
``PYFECT_WARN_BLOCKING`` watchdog, which says at import that it is not available, and not the
suite's own checks, whose reports say what they leave out.

Flakes-nightly run 46113196621 segfaulted on 3.14.10t as the stall watchdog read ``f_back``.
Each child here takes itself for a free-threaded build, so these run on every build, and ends
the process if anything calls ``sys._current_frames()``: raising there could go unseen, on a
watchdog's thread."""

# pyright: reportPrivateUsage=false

import gc
import subprocess
import sys
import textwrap
import threading
import weakref
from collections.abc import Callable
from pathlib import Path

import _leaked_threads
import _stalls
import pytest
from _stalls import _NO_SAMPLES
from _subprocess import SUBPROCESS_TIMEOUT

from pyfect import _blocking_watchdog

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


def test_a_timeout_says_that_the_stall_watchdog_has_no_samples(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    test = """
        import time
        import pyfect as fx

        def test_times_out():
            fx.run_blocking(fx.sync(lambda: time.sleep(1)))
            raise TimeoutError
        """
    out = _inner(pytester, monkeypatch, "_stalls", test)
    assert _NO_SAMPLES in out
    assert "no sample of the test thread" not in out


def test_a_test_past_its_limit_says_that_steps_were_not_checked(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    test = """
        import time
        import pyfect as fx
        from pyfect import testing

        @testing.effect(timeout="300 millis")
        def test_blocks():
            yield from fx.sync(lambda: time.sleep(1))
        """
    out = _inner(pytester, monkeypatch, "_stalls", test)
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


@pytest.mark.parametrize(
    "read",
    [
        lambda _: _stalls._current_threads(),
        lambda thread: _blocking_watchdog._running(thread.ident or -1, sys._getframe()),
        _leaked_threads._running,
    ],
    ids=["stalls", "blocking_watchdog", "leaked_threads"],
)
def test_reading_the_frames_keeps_no_threads_values_alive(
    read: Callable[[threading.Thread], object],
):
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
    gc.collect()
    gc.disable()
    try:
        read(thread)
        finish.set()
        thread.join()
        assert held[0]() is None
    finally:
        finish.set()
        gc.enable()
