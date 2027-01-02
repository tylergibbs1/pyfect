"""Reads and writes inside ``atom.batch`` beyond Effect's tests: what a read there rebuilds
loses neither a failure nor a later rebuild."""

from collections.abc import Callable

import pytest
from oracle._atom_timers import FakeTimers, timers

from pyfect.reactivity import atom

__all__ = ["timers"]


class Broken(Exception):
    pass


def test_a_read_through_unobserved_atoms_sees_the_batch_so_far(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    total = count.map(lambda n: n * 2).map(lambda n: n + 1)
    assert registry.get(total) == 3
    seen: list[int] = []

    def body() -> None:
        registry.set(count, 2)
        seen.append(registry.get(total))

    atom.batch(body)
    assert seen == [5]


def test_a_finalizer_failing_under_a_read_still_leaves_the_new_value(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    doubled = count.map(lambda n: n * 2)
    builds: list[int] = []

    def read(get: atom.AtomContext) -> int:
        value = get(doubled)
        builds.append(value)

        def finalizer() -> None:
            if value == 2:
                raise Broken

        get.add_finalizer(finalizer)
        return value

    total = atom.make(read)
    registry.mount(total)

    def body() -> None:
        registry.set(count, 2)
        registry.get(total)

    with pytest.raises(Broken):
        atom.batch(body)
    assert registry.get(total) == 4
    assert builds == [2, 4]


@pytest.mark.parametrize("batched", [False, True])
def test_a_called_function_atom_runs_when_nobody_observes_it(batched: bool, timers: FakeTimers):
    registry = timers.registry()
    runs: list[int] = []

    def run(n: int, _get: atom.FnContext) -> int:
        runs.append(n)
        return n

    save = atom.fn_sync(run)
    if batched:
        atom.batch(lambda: registry.set(save, 1))
    else:
        registry.set(save, 1)
    assert runs == [1]


def test_an_observed_atoms_finalizer_runs_when_the_batch_rebuilds_it(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    log: list[str] = []

    def read(get: atom.AtomContext) -> int:
        value = get(count)
        get.add_finalizer(lambda: log.append(f"end {value}"))
        log.append(f"start {value}")
        return value

    registry.mount(atom.make(read))

    def body() -> None:
        registry.set(count, 2)
        log.append("written")

    atom.batch(body)
    assert log == ["start 1", "written", "end 1", "start 2"]


def test_a_result_of_a_build_the_batch_outdated_does_not_end_its_rebuild(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    doubled = count.map(lambda n: n * 2)
    arrive: list[Callable[[], None]] = []

    def read(get: atom.AtomContext) -> int:
        value = get(doubled)
        arrive.append(lambda: get.set_self(value))
        return 0

    late = atom.make(read)
    registry.mount(late)

    def body() -> None:
        registry.set(count, 2)
        arrive[0]()

    atom.batch(body)
    assert registry.get(late) == 0
    arrive[1]()
    assert registry.get(late) == 4
