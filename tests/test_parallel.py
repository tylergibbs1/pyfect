"""tests/_parallel.py: in-order files and database tests keep to one xdist worker, in random
order runs too, and a file that leaves process state changed fails."""

import inspect
from pathlib import Path

import _parallel
import _source
import pytest
import test_doc_snippets
from _subprocess import SUBPROCESS_TIMEOUT


@pytest.fixture(autouse=True)
def _plugin_importable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(_parallel.__file__).parent))


_SEQUENCE = """
import pytest

pytestmark = pytest.mark.in_order
seen = []

{tests}
"""


def _sequence(count: int) -> str:
    tests = "\n".join(
        f"def test_{i:02d}():\n    assert seen == list(range({i}))\n    seen.append({i})\n"
        for i in range(count)
    )
    return _SEQUENCE.format(tests=tests)


def _independent(count: int) -> str:
    return "\n".join(f"def test_{i:02d}():\n    pass\n" for i in range(count))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_an_in_order_file_runs_in_order_on_one_worker_in_a_random_parallel_run(
    pytester: pytest.Pytester, seed: int
):
    pytester.makepyfile(test_sequence=_sequence(20), test_other=_independent(20))
    result = pytester.runpytest_subprocess(
        "-p", "_parallel", "-p", "randomly", f"--randomly-seed={seed}", "-n", "3"
    )
    result.assert_outcomes(passed=40)


def test_the_scope_of_a_test() -> None:
    marked = "pytestmark = pytest.mark.in_order\n"
    assert _parallel.scope_of("t/test_a.py::test_x", marked) == "in-order:t/test_a.py"
    assert _parallel.scope_of("t/test_a.py::test_x[mysql]", "") == "container:mysql"
    assert (
        _parallel.scope_of("t/test_a.py::test_x[sqlite]", "from . import _mysql, _mssql\n")
        == "container:mysql+mssql"
    )
    assert _parallel.scope_of("t/test_a.py::test_x[mssql]", "from . import _mysql, _mssql\n") == (
        "container:mssql"
    )
    assert _parallel.scope_of("t/test_a.py::test_x[pyfect.sql.mssql.layer]", "") == (
        "container:mssql"
    )
    # A database only mentioned (a docstring, another dialect's name in prose) is not used.
    assert _parallel.scope_of("t/test_a.py::test_x", '"""Unlike mysql."""\n') == (
        "t/test_a.py::test_x"
    )


def test_a_file_that_leaves_the_environment_changed_fails(pytester: pytest.Pytester):
    pytester.makepyfile(
        test_leak="""
        import os

        def test_sets():
            os.environ["PYFECT_LEFT_BEHIND"] = "1"
        """,
        test_after="""
        import os

        def test_reads():
            assert "PYFECT_LEFT_BEHIND" not in os.environ
        """,
    )
    result = pytester.runpytest_subprocess("-p", "_parallel", "-p", "no:randomly")
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*this file left os.environ (PYFECT_LEFT_BEHIND) changed*"])


def test_a_file_that_leaves_a_signal_handler_installed_fails_naming_the_signal(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_handler="""
        import signal

        def test_installs():
            signal.signal(signal.SIGUSR1, lambda *_: None)
        """
    )
    result = pytester.runpytest_subprocess("-p", "_parallel", "-p", "no:randomly")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*this file left signal handlers (SIGUSR1) changed*"])


_CONTEXT_VAR = """
import contextvars
import warnings

import pytest

flag = contextvars.ContextVar("pyfect_test_flag", default=None)
counter = contextvars.ContextVar("pyfect_test_counter")
counter.set(0)

{tests}
"""


def test_a_file_that_leaves_a_context_var_set_fails_naming_the_test(pytester: pytest.Pytester):
    # PR #469: a test set a ContextVar in the test thread's own context, and the tests after it
    # in the same process saw the value, so they failed in some random orders only.
    pytester.makepyfile(
        test_leak=_CONTEXT_VAR.format(
            tests="""
def test_sets():
    flag.set("left")
    counter.set(1)

def test_reads():
    assert flag.get() == "left"
"""
        ),
        test_after=_CONTEXT_VAR.format(tests="def test_reads():\n    assert counter.get() == 0\n"),
    )
    result = pytester.runpytest_subprocess("-p", "_parallel", "-p", "no:randomly")
    result.assert_outcomes(passed=3, errors=1)
    result.stdout.fnmatch_lines(
        [
            (
                "*this file left contextvars [[]pyfect_test_counter (set by test_sets), "
                "pyfect_test_flag (set by test_sets; unset before, so it stays set)[]] changed; "
                "it is put back now*"
            )
        ]
    )


def test_a_file_that_sets_context_vars_in_a_copied_context_or_resets_them_passes(
    pytester: pytest.Pytester,
):
    pytester.makepyfile(
        test_copied=_CONTEXT_VAR.format(
            tests="""
def test_copies():
    contextvars.copy_context().run(flag.set, "inside")
    assert flag.get() is None

def test_resets():
    token = counter.set(5)
    counter.reset(token)

def test_sets_a_default_or_catches_warnings():
    # What they leave set reads as before: a variable's default, and on a free-threaded build
    # the warnings module's context, which every catch_warnings exit sets.
    flag.set(None)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")

@pytest.fixture(scope="module")
def shared():
    token = flag.set("module")
    yield
    flag.reset(token)

def test_in_a_module_fixture(shared):
    assert flag.get() == "module"
"""
        )
    )
    result = pytester.runpytest_subprocess("-p", "_parallel", "-p", "no:randomly")
    result.assert_outcomes(passed=4)


def test_a_quiet_random_parallel_run_prints_the_seed_that_repeats_it(pytester: pytest.Pytester):
    # CI runs with -q on top of addopts' -q, where pytest drops the header randomly prints in.
    pytester.makepyfile(test_some=_independent(3))
    result = pytester.runpytest_subprocess(
        "-q", "-q", "-p", "_parallel", "-p", "randomly", "--randomly-seed=1234", "-n", "2"
    )
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["random order: repeat it with -p randomly --randomly-seed=1234"])


_CRASHES_FIRST = """
import os
import signal


def test_0_crashes():
    os.kill(os.getpid(), signal.SIGKILL)  # no traceback, as CI's subinterpreter crash left


{rest}
"""


def test_a_worker_that_dies_ends_the_run_with_its_test_failed(pytester: pytest.Pytester):
    # CI (3.14, shard 4/5): a worker died while it still held a queued test after the others
    # had been told to stop. Its replacement got one test of the work put back and waited for
    # a second, or for a stop, before it would run it (a worker needs the next test to tear the
    # last one down), so the shard hung until the job's limit. The crashed test is not run
    # again: on a worker of its own it would only die again.
    pytester.makepyfile(test_crash=_CRASHES_FIRST.format(rest=_independent(3)))
    result = pytester.runpytest_subprocess(
        "-p", "_parallel", "-p", "no:randomly", "-n", "2", timeout=SUBPROCESS_TIMEOUT
    )
    result.assert_outcomes(passed=3, failed=1)
    result.stdout.fnmatch_lines(["*worker 'gw?' crashed while running*test_0_crashes*"])


def test_the_snippet_runs_are_scheduled_together() -> None:
    # They share one module fixture that starts every snippet the session holds. Snippets under
    # website/snippets/mysql/ and libsql/ were scheduled apart from the rest, so a second and a
    # third worker each started every snippet again, and the one test each ran waited behind
    # them past the hang timeout. Every test that takes the fixture counts.
    file = Path(__file__).with_name("test_doc_snippets.py")
    text = file.read_text(encoding="utf-8")
    snippets = file.parent.parent / "website" / "snippets"
    users = [
        test
        for test, function in vars(test_doc_snippets).items()
        if test.startswith("test_") and "runs" in inspect.signature(function).parameters
    ]
    assert "test_cluster_snippet_with_a_slow_drain" in users
    scopes = {
        _parallel.scope_of(f"tests/{file.name}::{test}[{path.relative_to(snippets)}]", text)
        for path in _source.files(snippets)
        for test in users
    }
    assert len(scopes) == 1, scopes
