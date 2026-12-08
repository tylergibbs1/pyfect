"""The JSON value type shared by the schema, JSON Patch and JSON Schema
modules."""

from collections.abc import Mapping, Sequence
from typing import cast

type JsonValue = bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue] | None
"""A JSON value (Effect's ``Json`` type): a list or tuple for an array, a
string-keyed mapping for an object. ``pyfect.encoding.Json`` (what
``json.loads`` returns) is one."""


def json_equal(a: object, b: object) -> bool:
    """Structural equality of JSON values, as Effect's ``Equal.equals``
    compares them: ``True`` is not ``1``, ``1`` is ``1.0``, and a list
    equals a tuple with the same items."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        left = cast("Mapping[object, object]", a)
        right = cast("Mapping[object, object]", b)
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        left_items = cast("Sequence[object]", a)
        right_items = cast("Sequence[object]", b)
        return len(left_items) == len(right_items) and all(
            json_equal(x, y) for x, y in zip(left_items, right_items, strict=True)
        )
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(cast("object", a)) is type(b) and a == b
