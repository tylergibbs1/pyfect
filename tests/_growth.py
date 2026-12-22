"""How a piece of work grows with its input, for inputs a peer chooses: the one helper for
tests that bound it (linear, not quadratic; cheap).

Count the work when you can (visits, comparisons, steps through a hook, as
``test_semaphore_queue_cost`` and ``test_equal_depth`` do). Measure it here when the work
that can blow up runs where nothing counts it: ``re`` backtracking, ``str.find`` over a
growing buffer, a buffer copied on every token, or a string attribute appended to (CPython's
in-place ``str +=`` only applies to a local variable; JavaScript's ropes, which Effect relies
on, make the same code linear there).

``growth`` measures a piece of work at a size and at ``factor`` times it (``FACTOR`` unless
given): linear work grows ``factor`` times, ``n log n`` a little more, quadratic work
``factor**2`` times; ``EXPONENT`` sits between. Times are the thread's CPU time (the
process's, ``clock=time.process_time``, for work that can move to other threads) with the
collector off, so waiting for a CPU on a loaded machine does not count; the two sizes are
measured in turn (the order flipping each round), the least of ``SAMPLES`` samples each, so
a slow sample or stretch does not decide it (a CPU time can only grow with interference, so
the least is the closest to the work's own). A sample lasts at least ``SAMPLE_SECONDS`` (the work
runs back to back until it does), and a sample of the smaller size runs it ``factor`` times
as often, so both samples of linear work last about as long and meet the same neighbours
(a short sample slips between a busy neighbour's bursts more often than a long one does).
The size first doubles until the small run takes ``MIN_SECONDS``, so fixed costs do not
hide the growth, or halves while it takes over ``MAX_SECONDS`` and its time halves too, since
a comparison costs about 70 times the small run.

Work can cost more per unit past some size without growing faster: an input outgrowing a CPU
cache, or buffers that start to be faulted in from the OS on every run once the allocator
hands them back. Over one comparison that step can look superlinear, so a ratio over the
bound is judged again over a span of ``SPAN`` times the size, from a quarter of the smaller
size to twice the larger, the two ends in one comparison: the growth exponent over the span
(the log of the time ratio over the log of the size ratio) must stay within the bound's. Over
a wide span a constant step thins out toward exponent 1, while quadratic work stays at 2.
Never time a growth check with a wall clock (``tests/test_growth_checks.py``).
"""

from __future__ import annotations

import gc
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass

FACTOR = 8
BOUND = 24
"""Linear work grows 8 times, ``n log n`` about 10, ``n ** 1.5`` about 23, quadratic 64."""
EXPONENT = math.log(BOUND, FACTOR)
"""The growth exponent ``BOUND`` allows, about 1.53, for steps of other factors."""
GUARD_MARGIN = float(os.environ.get("PYFECT_GUARD_MARGIN", "1"))
"""Bounds are this many times looser. ``scripts/check_regression_guards.py`` sets 1.5, so a
test caught its bug only if it would still have with a looser bound: big_decimal's digit run
grew 27x against 24 on macOS and under 24 on CI's runner."""
GUARD_FACTOR = 16
"""The step a timing test that guards a regression (``tests/_guards.py``) measures over. Over
``FACTOR`` a quadratic grows at most 64 times against a bound of 36 with the guard margin, and
one with a linear part in it fell under that on CI's runner; over 16 it grows 256 times against
104. A count (``tests/_copies.py``) is better still where one fits: it does not depend on load."""
MIN_SECONDS = 0.002
MAX_SECONDS = 0.02
"""A small run of 50 ms made one check cost 4 s on a fast machine, and outlast the 60 s hang
alarm on CI's loaded runner."""
HALVES = (0.45, 0.55)
"""The share of its time that work which halves with its size takes at half of it. Only such
work is judged at a smaller size: quadratic work takes a quarter, and there its fixed costs
could hide it."""
MAX_SIZE = 1 << 22
RUNS = 3
SAMPLE_SECONDS = 0.002
"""Each sample of a comparison runs the work back to back until it lasts this long. On a
2-CPU container running four measuring processes, samples of a linear parser run shorter
than 0.5 ms spread up to 1.44 times their median, longer ones stayed within 1.06 at the 90th
percentile; 2 ms leaves a margin of four."""
SAMPLES = 4
"""Samples per side of a comparison; the least decides. Even, so each side runs first as often
as second, and a speed that flips between samples falls on both sides alike. Their median
would let a slow stretch over two samples of one side hide quadratic work
(``test_a_slow_stretch_anywhere_does_not_hide_quadratic_work``)."""
YOUNG = 1
"""The generations collected before measuring: the garbage earlier runs left. A full
collection walks the whole test process's heap (40 to 120 ms a call) and changes nothing
measured: the collector is off while the work runs."""

type Work = Callable[[], object]
type Make = Callable[[int], Work]
"""Given a size, the work at that size (built before the clock starts)."""
type Clock = Callable[[], float]
"""``time.thread_time`` unless the work can move to other threads: then ``time.process_time``."""


def cpu(work: Work, runs: int = RUNS, *, clock: Clock = time.thread_time) -> float:
    """The least CPU time (the thread's, by default) of ``runs`` runs of ``work``."""
    return _least((work,), runs, clock)[0]


PAIR_SAMPLE_SECONDS = 0.05
"""A ``cpu_pair`` sample lasts at least this long: quicker work runs back to back until it
does. CI's loaded runner measured each of three single runs of a 2.4 ms parse at 5.4 ms or more
against 2.4 ms for one of the other side's, and in a 4-CPU container under ``pytest -n 4`` a
0.2 ms parse's least of three single runs reached 3 ms."""


def cpu_pair(first: Work, second: Work, *, clock: Clock = time.thread_time) -> tuple[float, float]:
    """The CPU time of one run of each of two pieces of work: the least of ``RUNS`` samples
    each, taken in turn, so a stretch in which the machine runs slower (a lower clock speed, a
    busy neighbour sharing its cache) falls on both instead of inflating their ratio. The order
    flips each round (a b, b a, a b), so a speed that alternates between runs does not slow
    every run of one side. A sample is the average run of ``PAIR_SAMPLE_SECONDS`` of runs back
    to back (one run of slower work), so quick work is never judged on a few runs a neighbour
    happened to slow; a first run quicker than that only sizes the samples."""
    times: tuple[list[float], list[float]] = ([], [])
    counts = [1, 1]
    works = (first, second)
    enabled = gc.isenabled()
    gc.collect(YOUNG)
    gc.disable()
    try:
        order = [0, 1]
        while len(times[0]) < RUNS or len(times[1]) < RUNS:
            for index in order:
                work, count = works[index], counts[index]
                if len(times[index]) == RUNS:
                    continue
                start = clock()
                for _ in range(count):
                    work()
                seconds = clock() - start
                if count > 1 or seconds >= PAIR_SAMPLE_SECONDS:
                    times[index].append(seconds / count)
                else:
                    counts[index] = math.ceil(PAIR_SAMPLE_SECONDS / max(seconds, 1e-6))
            order.reverse()  # a b, b a, a b: each side runs both first and second
    finally:
        if enabled:
            gc.enable()
    return min(times[0]), min(times[1])


def _least(works: tuple[Work, ...], runs: int, clock: Clock) -> list[float]:
    best = [float("inf")] * len(works)
    enabled = gc.isenabled()
    gc.collect(YOUNG)
    gc.disable()
    try:
        order = list(enumerate(works))
        for _ in range(runs):
            for index, work in order:
                start = clock()
                work()
                best[index] = min(best[index], clock() - start)
            order.reverse()  # a b, b a, a b: each side runs both first and second
    finally:
        if enabled:
            gc.enable()
    return best


@dataclass(frozen=True, slots=True)
class Growth:
    size: int
    small: float
    large: float
    factor: int = FACTOR
    bound: float = BOUND
    """The ratio past which the work is superlinear."""

    @property
    def ratio(self) -> float:
        return self.large / max(self.small, 1e-6)

    @property
    def superlinear(self) -> bool:
        return self.ratio > self.bound

    @property
    def exponent(self) -> float:
        """The growth exponent the ratio shows: 1 for linear work, 2 for quadratic."""
        return math.log(max(self.ratio, 1e-9), self.factor)

    def __str__(self) -> str:
        return (
            f"size {self.size}: {self.small * 1000:.2f} ms, size {self.size * self.factor}: "
            f"{self.large * 1000:.2f} ms, {self.ratio:.1f}x (linear is {self.factor}x, "
            f"the bound {self.bound:.1f}x; exponent {self.exponent:.2f}, the bound's "
            f"{math.log(self.bound, self.factor):.2f})"
        )


def _compare(make: Make, size: int, factor: int, clock: Clock) -> tuple[float, float]:
    """The CPU time of one run at ``size`` and of one at ``factor`` times it: the least of
    ``SAMPLES`` samples each, taken in turn. A sample of each size runs the work until it
    lasts as long as one run of the larger size, and at least ``SAMPLE_SECONDS``, so both
    samples last about as long, however the work grows: a neighbour that slows only runs
    longer than its quiet stretches slows both alike."""
    small, large = make(size), make(size * factor)
    once = cpu(small, 1, clock=clock), cpu(large, 1, clock=clock)
    length = max(SAMPLE_SECONDS, once[1])
    runs = tuple(max(1, math.ceil(length / max(seconds, 1e-9))) for seconds in once)
    return _least_pair((small, large), (runs[0], runs[1]), clock)


def _least_pair(
    works: tuple[Work, Work], runs: tuple[int, int], clock: Clock
) -> tuple[float, float]:
    times: tuple[list[float], list[float]] = ([], [])
    enabled = gc.isenabled()
    gc.collect(YOUNG)
    gc.disable()
    try:
        order = [0, 1]
        for _ in range(SAMPLES):
            for index in order:
                work, count = works[index], runs[index]
                start = clock()
                for _ in range(count):
                    work()
                times[index].append((clock() - start) / count)
            order.reverse()  # each side runs both first and second
    finally:
        if enabled:
            gc.enable()
    return min(times[0]), min(times[1])


def growth(
    make: Make,
    size: int,
    max_size: int = MAX_SIZE,
    *,
    factor: int = FACTOR,
    bound: float | None = None,
    clock: Clock = time.thread_time,
) -> Growth:
    """``make``'s work at ``size`` (doubled until it takes ``MIN_SECONDS``, while
    ``factor`` times it stays within ``max_size``; halved while it takes over
    ``MAX_SECONDS`` and its time halves too) and at ``factor`` times that size.
    ``bound`` is ``factor ** EXPONENT`` unless given. However quick one run is, the work
    repeats until a sample lasts ``SAMPLE_SECONDS``, so every comparison is judged, on a fast
    machine as on a slow one. Nothing is measured past ``max_size``: the work may be refused
    there."""
    if size * factor > max_size:
        raise ValueError(f"size {size} times {factor} is past max_size {max_size}")
    seconds = cpu(make(size), clock=clock)
    while seconds < MIN_SECONDS and size * 2 * factor <= max_size:
        size *= 2
        seconds = cpu(make(size), clock=clock)
    while seconds > MAX_SECONDS and size > 1:
        half = cpu(make(size // 2), clock=clock)
        if not HALVES[0] <= half / seconds <= HALVES[1]:
            break
        size, seconds = size // 2, half
    small, large = _compare(make, size, factor, clock)
    limit = factor**EXPONENT if bound is None else bound
    return Growth(size, small, large, factor, limit * GUARD_MARGIN)


SPAN = 64
"""The size ratio over which a flagged comparison is judged again; it ends at twice the larger
size (as far as the first comparison's own doubling went) or at ``max_size``, past which
the work may be refused at once. A step in the cost per unit of up
to ``SPAN ** (exponent - 1)`` passes: 8.6 times at the default exponent (1.53, 8 times at
1.5), where CI measured steps of 2.8 and 3.8 (exponent 1.25 and 1.32 over the span), while
quadratic work shows 2."""


def superlinear(
    make: Make,
    size: int,
    max_size: int = MAX_SIZE,
    *,
    factor: int = FACTOR,
    bound: float | None = None,
    clock: Clock = time.thread_time,
) -> str | None:
    """How ``make``'s work grows past ``bound`` over ``factor`` times the size, and at the
    same exponent over ``SPAN`` times the size, or ``None``."""
    found = growth(make, size, max_size, factor=factor, bound=bound, clock=clock)
    if not found.superlinear:
        return None
    largest = min(found.size * factor * 2, max_size)
    smallest = max(1, largest // SPAN)
    span = largest // smallest
    allowed = span ** math.log(found.bound, factor)
    wide = Growth(smallest, *_compare(make, smallest, span, clock), span, allowed)
    return f"superlinear: {found}; over the span {wide}" if wide.superlinear else None


def is_near_linear(
    make: Make,
    size: int,
    max_size: int = MAX_SIZE,
    *,
    factor: int = FACTOR,
    bound: float | None = None,
    clock: Clock = time.thread_time,
) -> bool:
    return superlinear(make, size, max_size, factor=factor, bound=bound, clock=clock) is None


def assert_near_linear(
    make: Make,
    size: int,
    max_size: int = MAX_SIZE,
    *,
    factor: int = FACTOR,
    bound: float | None = None,
    clock: Clock = time.thread_time,
) -> None:
    """Fails when ``make``'s work grows past ``bound`` (see ``superlinear``)."""
    problem = superlinear(make, size, max_size, factor=factor, bound=bound, clock=clock)
    assert problem is None, problem
