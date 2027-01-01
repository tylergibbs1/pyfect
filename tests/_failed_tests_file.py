"""With ``PYFECT_FAILED_TESTS`` naming a file, writes the id of each test or file that fails to
it, one JSON string a line, for ``scripts/flakes.py``. pytest's own summary cannot be read back: in
CI it holds each failure's whole message, which can hold the summary of another pytest run."""

import json
import os
from pathlib import Path

import pytest

VARIABLE = "PYFECT_FAILED_TESTS"


class _FailedTestsFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def _write(self, report: pytest.TestReport | pytest.CollectReport) -> None:
        if report.failed:
            with self._path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(report.nodeid) + "\n")

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self._write(report)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self._write(report)


def pytest_configure(config: pytest.Config) -> None:
    # Taken out of the environment: xdist's workers and the pytest runs tests start inherit it.
    path = os.environ.pop(VARIABLE, None)
    if path is not None:
        config.pluginmanager.register(_FailedTestsFile(Path(path)), "failed-tests-file")
