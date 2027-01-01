"""No test can leave a schema compiler installed for the tests after it.

A test that imported ``pyfect.schema.jit_compiler.install`` (a walk over every
module did) used to compile every schema parsed in the rest of the run.
``conftest.py`` fails such a test and resets the registry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

_CONFTEST = Path(__file__).with_name("conftest.py")


def _run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, source: str
) -> pytest.RunResult:
    """In a process of its own: the suite's plugins take signals this one's already use."""
    monkeypatch.setenv("PYTHONPATH", str(_CONFTEST.parent))
    pytester.makeconftest(_CONFTEST.read_text())
    pytester.makepyfile(source)
    return pytester.runpytest_subprocess("-p", "no:randomly", timeout=SUBPROCESS_TIMEOUT)


def test_a_test_that_leaves_the_jit_installed_fails_and_the_next_parses_by_interpreting(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = """
        from pyfect.schema.compiler import _registry


        def test_installs():
            import pyfect.schema.jit_compiler.install


        def test_after():
            assert not _registry.active()
        """
    result = _run(pytester, monkeypatch, source)
    result.assert_outcomes(passed=2, errors=1)
    result.stdout.fnmatch_lines(["*this test left a schema compiler installed*"])


def test_collecting_tests_that_install_the_jit_stops_the_run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = """
        import pyfect.schema.jit_compiler.install


        def test_nothing():
            pass
        """
    result = _run(pytester, monkeypatch, source)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*collecting the tests left a schema compiler installed*"])
