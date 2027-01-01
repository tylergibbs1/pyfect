"""Grows the interpreter's table of interned strings once, after collection, so no test's memory
bound pays for it (``tests/test_interned_strings.py``). Growing leaves it room for twice the
strings interned by then, far more than a run's tests add."""

import sys
import tracemalloc

import pytest

_BATCH = 1024
_GROWN = 200_000
"""Bytes: over twice what a batch of strings takes, and under any grown table of 4,000 strings."""
_MOST_BATCHES = 2048


def _grow_the_table() -> None:
    tracemalloc.start()
    try:
        for batch in range(_MOST_BATCHES):
            before, _ = tracemalloc.get_traced_memory()
            strings = [sys.intern(f"room {batch} {n}") for n in range(_BATCH)]
            after, _ = tracemalloc.get_traced_memory()
            del strings
            if after - before > _GROWN:
                return
    finally:
        tracemalloc.stop()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish() -> None:
    _grow_the_table()
