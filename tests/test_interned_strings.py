"""CPython keeps every interned string in one table, which it reallocates at double the size when
it fills: 7.7 MB in one block past 170,000 strings. A test measuring memory at that moment paid
for it: a 2 MB TOML number "held" 14.5 MB and an unread WebSocket 11.7 messages (flakes-nightly,
three nights in December 2026)."""

from pathlib import Path

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

_PROBE = """
import sys
import tracemalloc

import pytest

HELD = [sys.intern(f"held {n}") for n in range(120_000)]


@pytest.mark.parametrize("more", [100_000])
def test_probe(more):
    tracemalloc.start()
    try:
        for n in range(more):
            sys.intern(f"new {n}")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000
"""


def test_the_table_has_room_before_the_first_test_runs(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(test_probe=_PROBE)
    result = pytester.runpytest_subprocess("-p", "_interned_strings", timeout=SUBPROCESS_TIMEOUT)
    assert result.ret == 0, result.stdout.str()
