"""``Atom.initial_value_target`` names the end of the chain, as in 0.7.x: wrapping a wrapped
atom resolves the target through the inner wrapper. ``AtomRegistry.has`` follows the chain
as given (Effect 4.2.1) without changing what this attribute shows."""

from pyfect import schema as S
from pyfect.reactivity import atom


def test_initial_value_target_is_the_end_of_the_chain() -> None:
    source = atom.make(0.0)
    count = atom.with_refresh(source, "1 hour").serializable(key="count", schema=S.Number)
    debounced = atom.debounce(count, "1 second")
    assert count.initial_value_target is source
    assert debounced.initial_value_target is source
