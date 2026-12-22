"""``Atom.with_equality``: a comparison that raises stores nothing, so an atom that was being
rebuilt is not left holding its old value as if it were current (Effect-TS/effect#12058)."""

import pytest

import pyfect as fx
from pyfect import testing
from pyfect.reactivity import atom, atom_registry


class NotComparable(Exception):
    pass


def _raises(_a: object, _b: object) -> bool:
    raise NotComparable


@testing.effect
def test_a_derived_atom_whose_equality_raises_is_retried_on_the_next_read():
    """Effect Atom.test.ts: withEquality retries a derived atom on the next read when
    equality throws."""
    source = atom.make(0)
    derived = atom.make(lambda get: get(source)).with_equality(_raises)
    registry = atom_registry.make()

    assert registry.get(derived) == 0
    registry.set(source, 1)
    for _ in range(2):
        with pytest.raises(NotComparable):
            registry.get(derived)
    yield from fx.void


@testing.effect
def test_dependents_of_an_atom_whose_equality_raised_follow_its_recovery():
    broken = False

    def equals(a: int, b: int) -> bool:
        if broken:
            raise NotComparable
        return a == b

    source = atom.make(0)
    derived = atom.make(lambda get: get(source)).with_equality(equals)
    dependent = derived.map(lambda n: n * 10)
    registry = atom_registry.make()
    seen: list[int] = []
    registry.subscribe(dependent, seen.append)

    broken = True
    with pytest.raises(NotComparable):
        registry.set(source, 1)
    with pytest.raises(NotComparable):
        registry.get(dependent)
    broken = False
    assert registry.get(dependent) == 10
    registry.set(source, 2)
    assert registry.get(dependent) == 20
    assert seen == [10, 20]
    yield from fx.void


@testing.effect
def test_a_write_whose_equality_raises_is_rejected():
    count = atom.make(0).with_equality(_raises)
    registry = atom_registry.make()
    registry.mount(count)
    with pytest.raises(NotComparable):
        registry.set(count, 5)
    assert registry.get(count) == 0
    yield from fx.void
