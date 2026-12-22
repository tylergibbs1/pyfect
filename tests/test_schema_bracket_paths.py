"""``collect_bracket_path_entries`` on a tree that contains itself: a ``TypeError`` naming the
path where it does, not a ``RecursionError`` (Effect-TS/effect#11765). pyfect has no FormData or
URLSearchParams schemas, so the tests Effect wrote through them are written on the function."""

from typing import TypeIs

import pytest

from pyfect.schema import getter as G


def _is_str(value: object) -> TypeIs[str]:
    return isinstance(value, str)


collect = G.collect_bracket_path_entries(_is_str)


def test_a_tree_that_holds_itself_is_rejected_with_the_path():
    """collectBracketPathEntries rejects cycles with the field path"""
    tree: dict[str, object] = {}
    tree["self"] = tree
    with pytest.raises(TypeError, match=r"^Circular reference at self$"):
        collect(tree)

    items: list[object] = ["a"]
    items.append(items)
    with pytest.raises(TypeError, match=r"^Circular reference at items\[1\]$"):
        collect({"items": items})

    child: dict[str, object] = {}
    parent: dict[str, object] = {"child": child}
    child["parent"] = parent
    with pytest.raises(TypeError, match=r"^Circular reference at child\[parent\]$"):
        collect(parent)


def test_containers_shared_by_branches_are_written_in_each():
    """form encoders allow shared objects and arrays across branches"""
    shared = {"name": "Alice"}
    array = [shared]
    assert collect({"a": shared, "b": shared, "c": array, "d": array}) == [
        ("a[name]", "Alice"),
        ("b[name]", "Alice"),
        ("c[0][name]", "Alice"),
        ("d[0][name]", "Alice"),
    ]
