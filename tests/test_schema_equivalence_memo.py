"""``S.to_equivalence`` compiles a node once and keeps the result on that node (Effect
#10920, whose memo is a ``WeakMap`` by node): later calls, and other schemas holding the
node, reuse it, and it goes when the node does. Compilations are counted, not timed."""

from __future__ import annotations

import copy
import gc
import pickle
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import FunctionType
from typing import Any, TypedDict

import pytest
from _gc_census import counts_by_type

from pyfect import schema as S
from pyfect.option import Some
from pyfect.schema import ast
from pyfect.schema.issue import InvalidType

type _Equivalence = Callable[[Any, Any], bool]


class _Counted:
    """A number schema that counts how often its equivalence is compiled."""

    def __init__(self) -> None:
        self.compiled = 0
        self.schema = S.Number.override_to_equivalence(self._compile)

    def _compile(self) -> _Equivalence:
        self.compiled += 1
        return lambda a, b: a == b


class _Holder(TypedDict):
    value: float


class _Other(TypedDict):
    other: float


class _Tree(TypedDict):
    value: float
    children: tuple[_Tree, ...]


def test_a_second_call_compiles_nothing() -> None:
    leaf = _Counted()
    schema = S.Struct(_Holder, value=leaf.schema)
    first = S.to_equivalence(schema)
    assert S.to_equivalence(schema) is first
    assert leaf.compiled == 1


def test_schemas_holding_one_node_compile_it_once() -> None:
    leaf = _Counted()
    holder = S.to_equivalence(S.Struct(_Holder, value=leaf.schema))
    other = S.to_equivalence(S.Struct(_Other, other=leaf.schema))
    many = S.to_equivalence(S.Array(leaf.schema))
    assert leaf.compiled == 1
    assert holder({"value": 1}, {"value": 1}) and not other({"other": 1}, {"other": 2})
    assert many((1,), (1,)) and not many((1,), (2,))


def test_a_recursive_schema_compiles_its_parts_once_over_calls_and_depths() -> None:
    leaf = _Counted()
    schema = S.Struct(_Tree, value=leaf.schema)

    def tree(depth: int, value: float) -> _Tree:
        return {"value": value, "children": (tree(depth - 1, value),) if depth else ()}

    for depth in (1, 10, 30):
        equivalence = S.to_equivalence(schema)
        assert equivalence(tree(depth, 1), tree(depth, 1))
        assert not equivalence(tree(depth, 1), tree(depth, 2))
    assert leaf.compiled == 1


class _Person(S.Class):
    name: str
    friends: tuple[_Person, ...]


def test_a_recursive_class_is_compiled_once() -> None:
    equivalence = S.to_equivalence(_Person)
    assert S.to_equivalence(_Person) is equivalence
    ann = _Person(name="ann", friends=())
    assert equivalence(_Person(name="b", friends=(ann,)), _Person(name="b", friends=(ann,)))
    assert not equivalence(_Person(name="b", friends=(ann,)), _Person(name="b", friends=()))


def test_an_override_never_reaches_another_schema() -> None:
    plain = S.to_equivalence(S.Number)
    always = S.Number.override_to_equivalence(lambda: lambda _a, _b: True)
    never = always.override_to_equivalence(lambda: lambda _a, _b: False)
    same = {name: S.to_equivalence(s) for name, s in {"always": always, "never": never}.items()}
    assert same["always"](1, 2)
    assert not same["never"](1, 1)
    assert S.to_equivalence(S.Number)(1, 1) and not plain(1, 2)
    checked = always.check(S.is_greater_than(0))
    assert S.to_equivalence(checked) is not same["always"]
    items = S.to_equivalence(S.Array(never))
    assert items((), ()) and not items((1,), (1,))


def test_an_override_that_raises_is_tried_again() -> None:
    calls = 0

    def compile() -> _Equivalence:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("not ready")
        return lambda a, b: a == b

    schema = S.Array(S.Number.override_to_equivalence(compile))
    with pytest.raises(RuntimeError, match="not ready"):
        S.to_equivalence(schema)
    assert S.to_equivalence(schema)((1,), (1,))
    assert calls == 2


def _released(make: Callable[[], Any]) -> bool:
    """Whether what ``make``'s schema compiled to is freed with the schema, the schema it
    compiled nested nodes of being freed too."""
    schema = make()
    compiled = weakref.ref(S.to_equivalence(schema))
    assert compiled() is not None
    del schema
    gc.collect()
    return compiled() is None


def test_a_dropped_schema_takes_its_equivalence_with_it() -> None:
    def recursive() -> Any:
        box: list[Any] = []
        box.append(S.Array(S.suspend(lambda: box[0])))
        S.to_equivalence(box[0])([[]], [[]])
        return box[0]

    assert _released(lambda: S.Array(_Counted().schema))
    assert _released(lambda: S.Union(S.Array(S.Number), S.String))
    assert _released(recursive)


def test_a_schema_dropped_while_its_part_lives_on_is_freed() -> None:
    """The memo is on the node compiled, so a shared part never holds its holders."""
    shared = _Counted().schema
    assert _released(lambda: S.Array(shared))


def test_repeated_calls_keep_no_more_objects() -> None:
    schema = S.Struct(_Tree, value=S.Number)
    value: _Tree = {"value": 1, "children": ({"value": 2, "children": ()},)}
    assert S.to_equivalence(schema)(value, value)
    gc.collect()
    before = counts_by_type()[FunctionType]
    kept = [S.to_equivalence(schema) for _ in range(200)]
    gc.collect()
    assert counts_by_type()[FunctionType] - before < len(kept)


def test_threads_compiling_one_schema_agree_on_one_equivalence() -> None:
    workers = 8
    for _ in range(30):
        schema = S.Struct(_Holder, value=_Counted().schema)
        ready = Barrier(workers)

        def compile(schema: Any = schema, ready: Barrier = ready) -> object:
            ready.wait(10)
            return S.to_equivalence(schema)

        with ThreadPoolExecutor(workers) as pool:
            made = [f.result(20) for f in [pool.submit(compile) for _ in range(workers)]]
        assert all(one is made[0] for one in made)


def _pickled(error: S.SchemaError) -> S.SchemaError:
    restored: S.SchemaError = pickle.loads(pickle.dumps(error))
    return restored


@pytest.mark.parametrize("copied", [copy.deepcopy, _pickled])
def test_an_error_still_copies_once_its_schema_has_an_equivalence(
    copied: Callable[[S.SchemaError], S.SchemaError],
) -> None:
    """A ``SchemaError`` holds its schema's node, and what the node compiled to may be a
    local function, which does not pickle: the copy's node starts without it."""
    node = ast.Never()
    never: S.Codec[object] = S.Bottom(node)
    S.to_equivalence(never)
    error = S.SchemaError(InvalidType(node, Some(1)))
    assert copied(error).message == error.message
