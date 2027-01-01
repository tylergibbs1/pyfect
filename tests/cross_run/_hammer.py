"""Run the same shared-state operations from several runs on several threads at once.

Each thread makes its own runs (``fx.run_blocking``), as an app that calls into pyfect from a
thread pool does, so no two of them share a scheduler. A ``Case`` returns what went wrong: an
update lost, an item taken twice, a waiter never woken (``unfinished``), or an exception out of
a thread.
"""

from __future__ import annotations

import threading
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from _cpu_times import cpu_times
from _timing import settled

THREADS = 8
"""Threads per case: more than the cores of a CI runner, so threads are preempted mid-step."""


@dataclass(frozen=True)
class Case:
    """``run()`` does one batch of the work and returns the problems it found.
    ``test_cross_run.py`` repeats it while it has time, so keep a batch small: handing over to
    another thread takes microseconds on an idle machine and milliseconds on a loaded one.
    ``covers`` are the classes whose state it shares across runs (``test_cross_run.py`` checks
    every shared-state class is covered)."""

    name: str
    covers: tuple[type, ...]
    run: Callable[[], list[str]]


_barriers: list[threading.Barrier] = []


def barrier(parties: int = THREADS, action: Callable[[], None] | None = None) -> threading.Barrier:
    """A ``threading.Barrier`` that ``on_threads`` breaks when a thread raises, so the
    threads waiting at it for the one that raised fail at once instead of looking hung."""
    made = threading.Barrier(parties, action=action)
    _barriers.append(made)
    return made


def unfinished(pool: Sequence[threading.Thread], look: float = 5.0) -> list[str]:
    """What keeps the threads of ``pool`` that are still alive: a lost wake-up if, over ``look``
    seconds, none of them ran or waited for a CPU, as a parked thread does neither; else only a
    machine too slow for the case. The kernel counts a wait once it ends, so ``look`` is well
    over the longest all of a case's threads waited with every CPU busy (0.9 s)."""
    before = cpu_times(pool)
    time.sleep(look)
    after = cpu_times(pool)
    alive = [thread for thread in pool if thread.is_alive()]
    if not alive:
        return []
    working = [t.name for t in alive if t.ident and before.get(t.ident) != after.get(t.ident)]
    parked = [t.name for t in alive if t.name not in working]
    if working:
        return [f"slow, not hung: still working: {', '.join(working)}; parked: {parked}"]
    if not after:
        return [f"hung or slow (only Linux tells): {', '.join(parked)}"]
    return [f"hung (a lost wake-up): all parked: {', '.join(parked)}"]


def on_threads(work: Callable[[int], None], threads: int = THREADS) -> list[str]:
    """``work(i)`` on ``threads`` threads released together; the problems: what each raised,
    and why any are ``unfinished`` after ``HANG_SECONDS``."""
    start = barrier(threads)
    errors: list[str] = []

    def go(i: int) -> None:
        try:
            start.wait()
            work(i)
        except threading.BrokenBarrierError:
            pass  # Another thread raised; its error is the one reported.
        except BaseException:
            errors.append(f"thread {i}: {traceback.format_exc(limit=-6)}")
            for each in _barriers:
                each.abort()

    pool = [
        threading.Thread(target=go, args=(i,), name=f"cross-run-{i}", daemon=True)
        for i in range(threads)
    ]
    for thread in pool:
        thread.start()
    ended = settled(lambda: not any(thread.is_alive() for thread in pool))
    _barriers.clear()
    return errors + ([] if ended else unfinished(pool))


def expect(what: str, got: object, want: object) -> list[str]:
    return [] if got == want else [f"{what}: got {got!r}, want {want!r}"]
