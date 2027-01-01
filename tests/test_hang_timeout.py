"""A hung test fails instead of blocking the suite.

Two tx-core mutants (an uninterruptible body, a retry flag never cleared) were
caught only because the suite hung. ``tests/_timeout.py`` turns such a hang
into a test failure.
"""

from pathlib import Path

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

HANGING_TEST = """
import pyfect as fx

def test_waits_forever():
    fx.run_blocking(fx.tx(fx.tx_retry))
"""


def test_a_transaction_that_never_wakes_fails_the_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(HANGING_TEST)
    pytester.makeini("[pytest]\ntest_timeout = 0.5\n")
    result = pytester.runpytest_subprocess("-p", "_timeout", timeout=SUBPROCESS_TIMEOUT)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*test hung: still running after 0.5s*"])


SPINNING_LOOP_TEST = """
import asyncio
import time

def test_spins_in_the_loop():
    async def main():
        loop = asyncio.get_running_loop()

        def spin_in_a_callback():
            time.sleep(0.01)
            loop.call_soon(spin_in_a_callback)

        spin_in_a_callback()
        await asyncio.Event().wait()

    asyncio.run(main())
"""


def test_a_test_spinning_inside_an_asyncio_loop_fails_where_it_was_stuck(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asyncio runs callbacks catching every exception but ``KeyboardInterrupt`` and
    ``SystemExit`` (it reports the rest to the loop's exception handler), so an alarm that
    raised ``pytest.fail`` there was swallowed and the test hung for good."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(SPINNING_LOOP_TEST)
    pytester.makeini("[pytest]\ntest_timeout = 0.5\n")
    result = pytester.runpytest_subprocess("-p", "_timeout", timeout=SUBPROCESS_TIMEOUT)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*test hung: still running after 0.5s; stuck in:*",
            "*in spin_in_a_callback*",
            "*task Task-1 awaits in:*",
            "*in main*",
        ]
    )


POLLING_LOOP_TEST = """
import asyncio
import time

def test_polls_in_the_loop():
    async def main():
        loop = asyncio.get_running_loop()

        def poll_in_a_callback():
            time.sleep(0.003)
            loop.call_later(0.05, poll_in_a_callback)

        poll_in_a_callback()
        await asyncio.Event().wait()

    asyncio.run(main())
"""


def test_a_loop_mostly_between_its_callbacks_reports_the_callback(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop spends part of each turn in its own code, between callbacks; this one is there
    almost all the time. The report used to name wherever the alarm happened to land, so
    under CI load it named asyncio's ``run_forever`` instead of the spinning callback."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(POLLING_LOOP_TEST)
    pytester.makeini("[pytest]\ntest_timeout = 0.5\n")
    result = pytester.runpytest_subprocess("-p", "_timeout", timeout=SUBPROCESS_TIMEOUT)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*test hung: still running after 0.5s; stuck in:*",
            "*in poll_in_a_callback*",
            "*task Task-1 awaits in:*",
            "*in main*",
        ]
    )


def test_the_suite_loads_the_timeout_plugin(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.pluginmanager.has_plugin("_timeout")


WAITS_FOR_A_SLOW_SERVER = """
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import _timeout
from _snippet_runs import Run

pool = ThreadPoolExecutor(max_workers=1)


def slow_start():
    with _timeout.suspended():  # as SharedServer.get does, here on the pool's thread
        time.sleep(1.0)


def test_a_slow_server_start_is_waited_for_outside_the_alarm():
    assert Run(pool.submit(slow_start), pool.submit(lambda: "ran")).result() == "ran"


def test_a_slow_run_still_fails_as_hung():
    Run(None, pool.submit(time.sleep, 1.0)).result()


def test_a_start_on_another_thread_leaves_this_tests_alarm_running():
    starting = threading.Thread(target=slow_start)
    starting.start()
    time.sleep(0.8)
    starting.join()
"""


def test_a_snippet_waits_for_its_servers_start_outside_its_alarm(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI's clickhouse/connect.py failed as hung while the shared server's `docker run` was
    still inside its own deadline: the test's wait for its run included the start. A start on
    another thread used to stop (and later re-arm) whatever test the main thread was running."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(WAITS_FOR_A_SLOW_SERVER)
    pytester.makeini("[pytest]\ntest_timeout = 0.5\n")
    result = pytester.runpytest_subprocess(
        "-p", "_timeout", "-p", "no:randomly", timeout=SUBPROCESS_TIMEOUT
    )
    result.assert_outcomes(passed=1, failed=2)
    result.stdout.fnmatch_lines(
        [
            "*_ test_a_slow_run_still_fails_as_hung _*",
            "E *Failed: test hung: still running after 0.5s",
            "*_ test_a_start_on_another_thread_leaves_this_tests_alarm_running _*",
            "E *Failed: test hung: still running after 0.5s",
        ]
    )


STARVED_TEST = """
import os
import subprocess
import sys
import time

import pytest


@pytest.fixture(autouse=True)
def three_busy_processes_on_the_same_cpu():
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(3)]
    time.sleep(0.3)
    yield
    for process in busy:
        process.kill()
    for process in busy:
        process.wait()


def test_computes_for_half_its_limit():
    began = time.thread_time()
    while time.thread_time() - began < 0.5:
        pass


def test_computes_for_good():
    began = time.thread_time()
    try:
        while True:
            pass
    finally:
        print(f"computed for {time.thread_time() - began:.0f} s")
"""


@pytest.mark.skipif(
    not Path("/proc/self/schedstat").exists(), reason="run-queue time is Linux's schedstat"
)
def test_a_test_waiting_for_a_cpu_is_not_hung_and_one_that_never_ends_is(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every CPU busy, two tests that parse all of src/ failed as hung after 60 s in which
    they computed for 26 s and waited for a CPU for the rest."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(STARVED_TEST)
    pytester.makeini("[pytest]\ntest_timeout = 1\n")
    result = pytester.runpytest_subprocess(
        "-p", "_timeout", "-p", "no:randomly", timeout=SUBPROCESS_TIMEOUT
    )
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*_ test_computes_for_good _*",
            "E *Failed: test hung: still running after 1s",
            "the test also waited * s for a CPU, which its limit leaves out",
            "computed for 1 s",
        ]
    )
