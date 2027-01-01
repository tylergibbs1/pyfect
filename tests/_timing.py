"""Waiting for another thread in a test, without timing it.

``wait_until`` polls for something another thread does, failing only once a hang is
certain (``settled`` says whether it came, for a caller that reports what is stuck). It is
a hang detector, never a speed check: ``trials`` fits how often work runs to the machine's
speed, so a slow one doesn't look hung; growth checks measure CPU time
through ``tests/_growth.py``, and timing a test checks (a timeout firing, a retry
spacing) goes through the ``TestClock``. ``at_least`` checks real I/O took at least so
long (a server waiting out its own timer); it has no upper bound to give, as load only
ever slows a block down. Check that something real happens promptly by ordering it
before a later event instead, or by setting the slow path's timeout to ``PAST_ANY_TEST``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager

from pyfect import duration

PAST_ANY_TEST = duration.minutes(10)
"""A timeout no test lives to see, ten times the 60 s per-test alarm (``tests/_timeout.py``).
A test that checks something real happens promptly sets the slow path's timeout to this, so
taking that path fails the test as hung and nothing is timed."""

HANG_SECONDS = 30.0
"""How long ``wait_until`` polls before it calls a wait a hang, well under the 60 s
per-test alarm (``tests/_timeout.py``)."""


def settled(ready: Callable[[], bool], *, poll: float = 0.001) -> bool:
    """Poll ``ready`` until it is true; false once ``HANG_SECONDS`` have passed."""
    deadline = time.monotonic() + HANG_SECONDS
    while not ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)
    return True


def wait_until(ready: Callable[[], bool], *, what: str, poll: float = 0.001) -> None:
    """Poll ``ready`` until it is true; fail as hung after ``HANG_SECONDS``."""
    assert settled(ready, poll=poll), f"hung: waited {HANG_SECONDS:g}s for {what}"


def trials(at_least: int, at_most: int, seconds: float) -> Iterator[int]:
    """0, 1, 2, ...: ``at_least`` of them, then more until ``seconds`` have passed, at most
    ``at_most`` in all. For work whose cost is thread starts and cross-thread wakes, which
    grows with the load on the machine: a loaded one runs fewer trials, not out of time."""
    end = time.monotonic() + seconds
    n = 0
    while n < at_least or (n < at_most and time.monotonic() < end):
        yield n
        n += 1


@contextmanager
def at_least(seconds: float, *, what: str) -> Generator[None]:
    """Fail unless the block took ``seconds`` of real time or more."""
    started = time.monotonic()
    yield
    took = time.monotonic() - started
    assert took >= seconds, f"{what} took {took:.3f}s, under {seconds:g}s"


def print_steps() -> Callable[[str], None]:
    """Prints each step a test reaches with the seconds since it began: pytest shows them when
    the test times out, so its log says which step was slow. Nothing is checked against them."""
    began = time.perf_counter()
    return lambda step: print(f"{time.perf_counter() - began:.1f} s: {step}")
