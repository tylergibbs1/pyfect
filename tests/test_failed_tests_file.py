"""``tests/_failed_tests_file.py``: with ``PYFECT_FAILED_TESTS`` set, a run writes the ids of its
own failed tests to that file, whatever its output says (``scripts/flakes.py`` reads them)."""

import json
from pathlib import Path

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

_FAILS = '''
import subprocess
import sys

import pytest

INNER = """
def test_inner():
    assert False
"""


def test_runs_pytest(tmp_path):
    path = tmp_path / "test_inner.py"
    path.write_text(INNER)
    command = [sys.executable, "-m", "pytest", "-rfE", "-p", "_failed_tests_file", str(path)]
    done = subprocess.run(command, capture_output=True, text=True)
    assert "FAILED" in done.stdout
    raise RuntimeError(done.stdout)


def test_passes():
    pass


@pytest.fixture
def broken():
    raise OSError


def test_errors(broken):
    pass
'''


@pytest.mark.parametrize("args", [(), ("-n", "1")], ids=["no-xdist", "xdist"])
def test_only_the_runs_own_failures_are_written(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
):
    written = pytester.path / "failed"
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    monkeypatch.setenv("PYFECT_FAILED_TESTS", str(written))
    monkeypatch.setenv("CI", "true")  # where pytest's summary holds each message in full
    pytester.makepyfile(test_fails=_FAILS, test_not_collected="import no_such_module")
    result = pytester.runpytest_subprocess(
        *(
            "-rfE",
            "-p",
            "_failed_tests_file",
            "-p",
            "no:randomly",
            "--continue-on-collection-errors",
        ),
        *args,
        timeout=SUBPROCESS_TIMEOUT,
    )
    assert result.ret == pytest.ExitCode.TESTS_FAILED, result.stdout.str()
    assert sorted(map(json.loads, written.read_text().splitlines())) == [
        "test_fails.py::test_errors",
        "test_fails.py::test_runs_pytest",
        "test_not_collected.py",
    ]
