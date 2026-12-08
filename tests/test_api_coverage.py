"""The coverage tables in docs/coverage/ match what ``scripts/api_coverage.py``
computes now: an export that loses its pyfect counterpart, a stale rename or
a §4 key that no longer exists fails here. Reads Effect's source from the
``effect_checkout`` fixture."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLUSTERS = sorted(p.stem for p in (ROOT / "docs" / "coverage").glob("*.md"))


@pytest.mark.usefixtures("effect_checkout")
@pytest.mark.parametrize("cluster", CLUSTERS)
def test_saved_coverage_table_is_current(cluster: str) -> None:
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "api_coverage.py"), cluster, "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr


# Exports new in Effect 4.2 (milestone M21) that a core package ports. One that is ported by now
# fails the test below until it leaves this list, as a listed title fails the title guard.
OPEN_IN_M21 = {
    "core-a": {("Effect", "withSupervisor")},
    "core-b": {("Semaphore", "withPermitsTraced")},
}


def _missing(table: str) -> set[tuple[str, str]]:
    """(module, export) for each ``missing`` row, the module being the ``## `` heading above it."""
    module, found = "", set[tuple[str, str]]()
    for line in table.splitlines():
        if line.startswith("## "):
            module = line.removeprefix("## ").strip()
        elif line.startswith("| `") and "| missing |" in line:
            found.add((module, line.split("`")[1]))
    return found


@pytest.mark.parametrize("cluster", ["core-a", "core-b", "config-data"])
def test_cluster_has_no_missing_exports(cluster: str) -> None:
    table = (ROOT / "docs" / "coverage" / f"{cluster}.md").read_text()
    assert _missing(table) == OPEN_IN_M21.get(cluster, set())
