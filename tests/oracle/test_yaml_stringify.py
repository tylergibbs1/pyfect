"""Ports of Effect's ``encoding/Yaml.test.ts``: the ``stringify`` and
``stringifyAll`` blocks. Each test's docstring is the Effect test title; an
``it.each`` table is a parametrized test.

Effect checks each output with the ``yaml`` package and then with ``parse``;
here ``parse`` reads it back. ``parseAll`` is not ported yet, so a printed
stream is read back one document at a time. Python mappings: ``undefined`` has
no counterpart (``None`` is ``null``), so the ``undefined`` cases are left out;
a value's ``toJSON`` is its class's ``to_json``, as in ``JSON.stringify``'s
port; a ``bigint`` is an ``int``, which prints; a ``Map`` is a ``dict``, which
prints, so the unsupported values are a function, a set, bytes and instances.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pyfect.encoding import yaml
from pyfect.encoding.encoding_error import EncodingError
from pyfect.result import Err, Ok


def _printed(value: object, *, indent: int = 2) -> str:
    result = yaml.stringify(value, indent=indent)
    assert isinstance(result, Ok), result
    return result.value


def _failure(value: object) -> EncodingError:
    result = yaml.stringify(value)
    assert isinstance(result, Err), result
    error = result.error
    assert error.module == "Yaml"
    assert error.kind == "Encode"
    assert error.input is value
    return error


def _oracle(output: str) -> object:
    return yaml.parse(output)


def test_prints_scalars_nested_collections_and_empty_collections():
    """prints scalars, nested collections, and empty collections"""
    value = {
        "name": "effect",
        "enabled": True,
        "nothing": None,
        "ratio": 0.5,
        "tags": ["a", "b"],
        "empty": {},
        "none": [],
        "nested": {"list": [{"id": 1}, {"id": 2, "roles": ["admin"]}]},
    }
    output = _printed(value)
    assert output == (
        "name: effect\n"
        "enabled: true\n"
        "nothing: null\n"
        "ratio: 0.5\n"
        "tags:\n"
        "  - a\n"
        "  - b\n"
        "empty: {}\n"
        "none: []\n"
        "nested:\n"
        "  list:\n"
        "    - id: 1\n"
        "    - id: 2\n"
        "      roles:\n"
        "        - admin\n"
    )
    assert _oracle(output) == value


def test_round_trips_nested_sequences_and_root_scalars_through_the_reference_parser():
    """round-trips nested sequences and root scalars through the reference parser"""
    values: list[object] = [[[1, 2], [], [[None]]], "text", 42, None, True]
    for value in values:
        assert _oracle(_printed(value)) == value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain text", "plain text"),
        ("1.5.0", "1.5.0"),
        ("true", '"true"'),
        ("1", '"1"'),
        ("1_000", '"1_000"'),
        ("0x1F", '"0x1F"'),
        ("~", '"~"'),
        ("", '""'),
        ("- a", '"- a"'),
        ("a: b", '"a: b"'),
        ("a #b", '"a #b"'),
        (" x", '" x"'),
        ("x ", '"x "'),
        ("---", '"---"'),
    ],
)
def test_prints_a_string_so_it_re_parses_as_the_same_string(value: str, expected: str):
    """prints %j as %s so it re-parses as the same string"""
    output = _printed(value)
    assert output == f"{expected}\n"
    assert _oracle(output) == value


def test_quotes_strings_and_keys_that_start_with_a_document_marker():
    """quotes strings and keys that start with a document marker"""
    assert _printed("---x") == '"---x"\n'
    assert _printed("...x") == '"...x"\n'
    assert _printed({"---a": 1}) == '"---a": 1\n'


def test_quotes_mapping_keys_that_would_re_parse_as_other_types():
    """quotes mapping keys that would re-parse as other types"""
    # JavaScript lists the integer-like key "1" first; a dict keeps insertion order.
    value = {"true": 1, "1": 2, "a: b": 3, "": 4}
    output = _printed(value)
    assert output == '"true": 1\n"1": 2\n"a: b": 3\n"": 4\n'
    assert _oracle(output) == value


def test_quotes_strings_and_keys_that_yaml_1_1_parsers_read_as_other_types():
    """quotes strings and keys that YAML 1.1 parsers read as other types"""
    values = ["no", "Yes", "ON", "off", "y", "N", "2024-01-01", "2001-12-14t21:59:43.10-05:00"]
    for value in values:
        output = _printed({value: value})
        assert output == f'"{value}": "{value}"\n'
        assert _oracle(output) == {value: value}


def test_quotes_the_merge_key_so_it_stays_a_literal_key():
    """quotes the merge key so it stays a literal key"""
    value = {"<<": {"a": 1}, "b": 2}
    output = _printed(value)
    assert output == '"<<":\n  a: 1\nb: 2\n'
    assert _oracle(output) == value


def test_fails_for_keys_that_do_not_fit_an_implicit_key_once_printed():
    """fails for keys that do not fit an implicit key once printed"""
    longest = "k" * 1024
    assert _oracle(_printed({longest: 1})) == {longest: 1}

    for key in ["k" * 1025, "k" * 1022 + ": x"]:
        message = _failure({"nested": {key: 1}}).message
        assert "1024" in message
        assert "value.nested" in message


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("first\nsecond\n", "|\n  first\n  second\n"),
        ("first\nsecond", "|-\n  first\n  second\n"),
        ("first\n\n\n", "|+\n  first\n\n\n"),
        ("first\n\nthird\n", "|\n  first\n\n  third\n"),
        ("first \nsecond", '"first \\nsecond"\n'),
    ],
    ids=["clipped", "stripped", "kept", "with blank lines", "with trailing spaces"],
)
def test_prints_a_multiline_string_as_a_literal_block_scalar_when_representable(
    value: str, expected: str
):
    """prints a multiline string %s as a literal block scalar when it is representable"""
    output = _printed({"text": value})
    assert output == f"text: {expected}"
    assert _oracle(output) == {"text": value}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("\x80", '"\\x80"'),
        ("a\x9fb", '"a\\x9fb"'),
        ("\ufffe", '"\\ufffe"'),
        ("\ud800", '"\\ud800"'),
        ("a\nb\udc00", '"a\\nb\\udc00"'),
        ("a\ufeffb", '"a\\ufeffb"'),
        ("a\nb\ufeffc", '"a\\nb\\ufeffc"'),
        ("\U0001f600", "\U0001f600"),
    ],
    ids=[
        "a C1 control",
        "a C1 control inside text",
        "a non-character",
        "a lone surrogate",
        "a lone surrogate in a multiline string",
        "an interior byte order mark",
        "an interior byte order mark in a multiline string",
        "a supplementary character, left plain",
    ],
)
def test_escapes_so_the_output_contains_only_printable_characters(value: str, expected: str):
    """escapes %s so the output contains only printable characters"""
    output = _printed(value)
    assert output == f"{expected}\n"
    assert _oracle(output) == value


def test_escapes_an_interior_byte_order_mark_in_a_mapping_key():
    """escapes an interior byte order mark in a mapping key"""
    assert _printed({"a\ufeffb": 1}) == '"a\\ufeffb": 1\n'


def test_prints_non_finite_numbers_and_negative_zero_so_they_round_trip():
    """prints non-finite numbers and negative zero so they round-trip"""
    output = _printed([math.inf, -math.inf, math.nan, -0.0, 1e21])
    assert output == "- .inf\n- -.inf\n- .nan\n- -0.0\n- 1e+21\n"
    infinity, negative_infinity, nan, zero, large = cast("list[float]", _oracle(output))
    assert (infinity, negative_infinity, large) == (math.inf, -math.inf, 1e21)
    assert math.isnan(nan)
    assert zero == 0
    assert math.copysign(1.0, zero) == -1.0


class _Replaced:
    """A value that ``to_json`` replaces (Effect's ``{ toJSON: ... }``)."""

    def __init__(self, form: object) -> None:
        self.form = form

    def to_json(self) -> object:
        return self.form


def test_omits_undefined_properties_prints_undefined_items_as_null_and_applies_to_json():
    """omits undefined properties, prints undefined items as null, and applies toJSON"""
    value = {"items": [None, 1], "custom": _Replaced({"replaced": True})}
    assert _printed(value) == "items:\n  - null\n  - 1\ncustom:\n  replaced: true\n"
    # A to_json giving a timestamp's text prints it quoted, as YAML 1.1 reads it as a date.
    assert _printed(_Replaced("2024-01-02T03:04:05.000Z")) == '"2024-01-02T03:04:05.000Z"\n'
    assert _printed([None, None]) == "- null\n- null\n"


class _Revoked:
    """Any look at it after its ``to_json`` raises (Effect's revoked proxy)."""

    def __init__(self) -> None:
        self.revoked = False

    def to_json(self) -> str:
        self.revoked = True
        return "text"

    def __getattribute__(self, name: str) -> Any:
        if name not in ("to_json", "revoked", "__dict__", "__class__") and object.__getattribute__(
            self, "revoked"
        ):
            raise RuntimeError(f"read {name} after to_json")
        return object.__getattribute__(self, name)


def test_does_not_inspect_a_value_after_its_to_json_has_replaced_it():
    """does not inspect a value after its toJSON has replaced it"""
    assert _printed(_Revoked()) == "text\n"
    assert _printed({"a": _Revoked(), "b": [_Revoked()]}) == "a: text\nb:\n  - text\n"


class _Appending:
    def __init__(self, items: list[object]) -> None:
        self.items = items

    def to_json(self) -> int:
        self.items.append(2)
        return 1


def test_terminates_when_an_item_s_to_json_appends_to_its_own_array():
    """terminates when an item's toJSON appends to its own array"""
    items: list[object] = []
    items.append(_Appending(items))
    assert isinstance(yaml.stringify(items), Ok)


def test_indents_nested_collections_by_the_indent_option():
    """indents nested collections by the indent option"""
    assert (
        _printed({"a": {"b": [1, {"c": 2}]}}, indent=4)
        == "a:\n    b:\n        - 1\n        - c: 2\n"
    )


class _Point:
    def __init__(self) -> None:
        self.x = 1


@pytest.mark.parametrize(
    ("value", "path"),
    [
        ({"handlers": [lambda: 1]}, "value.handlers[0]"),
        ({"s": object()}, "value.s"),
        ({"m": {1, 2}}, "value.m"),
        ({"b": b"bytes"}, "value.b"),
        ({"d": _Point()}, "value.d"),
        ({"nested": {1: "a"}}, "value.nested"),
    ],
    ids=["a function", "an object", "a set", "bytes", "a class instance", "an int key"],
)
def test_fails_with_the_path_of_an_unsupported_value(value: object, path: str):
    """fails with the path of %s"""
    assert path in _failure(value).message


def test_fails_with_the_path_of_a_cycle_and_prints_shared_references_inline():
    """fails with the path of a cycle and prints shared references inline"""
    cyclic: dict[str, list[object]] = {"items": []}
    cyclic["items"].append(cyclic)
    assert "value.items[0]" in _failure(cyclic).message

    shared = {"port": 1}
    assert _printed([shared, shared]) == "- port: 1\n- port: 1\n"


def _nest(depth: int, inner: object, wrap: Callable[[object], object]) -> object:
    value = inner
    for _ in range(depth):
        value = wrap(value)
    return value


def test_fails_with_the_path_of_collections_nested_deeper_than_parse_accepts():
    """fails with the path of collections nested deeper than parse accepts"""
    # 1000 collections, counting the empty innermost one, as ``parse`` does.
    deepest = _nest(999, [], lambda value: [value])
    assert _oracle(_printed(deepest)) == deepest
    cases = [
        (_nest(1000, [], lambda value: [value]), "value" + "[0]" * 1000),
        (_nest(1000, {}, lambda value: {"a": value}), "value" + ".a" * 1000),
        # Deep enough to overflow the stack, but fails at the same collection.
        (_nest(100_000, 1, lambda value: [value]), "value" + "[0]" * 1000),
    ]
    for value, path in cases:
        message = _failure(value).message
        assert "depth" in message.lower()
        assert message.endswith(f" at {path}"), message[-60:]


def test_prints_a_document_stream_the_reference_parser_reads_back():
    """prints a document stream the reference parser reads back"""
    documents: list[object] = [{"a": 1}, None, ["x"], "---"]
    result = yaml.stringify_all(documents)
    assert isinstance(result, Ok)
    output = result.value
    assert output == 'a: 1\n---\nnull\n---\n- x\n---\n"---"\n'
    assert [yaml.parse(text) for text in output.split("\n---\n")] == documents


def test_prints_an_empty_stream_as_an_empty_string_and_forwards_the_indent_option():
    """prints an empty stream as an empty string and forwards the indent option"""
    assert yaml.stringify_all([]) == Ok("")
    assert yaml.stringify_all(iter([{"a": [1]}]), indent=4) == Ok("a:\n    - 1\n")


def test_fails_with_the_document_index_of_an_unsupported_value():
    """fails with the document index of an unsupported value"""
    result = yaml.stringify_all([1, {"n": object()}])
    assert isinstance(result, Err)
    assert result.error.module == "Yaml"
    assert result.error.kind == "Encode"
    assert "value[1].n" in result.error.message


class _ArrayLike:
    """``{ 0: "a", length: 1 }``: indexable, not iterable."""

    def __len__(self) -> int:
        return 1

    def __getitem__(self, index: int) -> str:
        if index > 0:
            raise IndexError(index)
        return "a"


def test_fails_for_a_stream_that_is_not_iterable():
    """fails for a stream that is not iterable"""
    for values in [42, _ArrayLike()]:
        result = yaml.stringify_all(values)  # pyright: ignore[reportArgumentType]
        assert isinstance(result, Err)
        assert result.error.module == "Yaml"
        assert result.error.kind == "Encode"


def test_rejects_an_indent_that_is_not_a_positive_integer():
    """(pyfect) Effect's ``Indent must be a positive integer``, as a failure"""
    for indent in (0, -1, True):
        result = yaml.stringify({"a": [1]}, indent=indent)
        assert isinstance(result, Err)
        assert "Indent must be a positive integer" in result.error.message


_NUMBERS: list[object] = [1.0, -0.0, 0.0, 1e20, -3.0, 2.5, 1e21, 1e-7, math.inf, -math.inf]


def _same_number(found: object, expected: object) -> bool:
    if type(found) is not type(expected):
        return False
    if isinstance(expected, float) and isinstance(found, float):
        return math.copysign(1.0, found) == math.copysign(1.0, expected) and found == expected
    return found == expected


def test_round_trips_floats_and_ints_keeping_their_type():
    """(pyfect) a whole float prints as a float, so ``parse`` reads it back as a ``float``,
    not an ``int`` (JavaScript has one number type; ``1.0`` prints as ``1`` in Effect)"""
    values: list[object] = [*_NUMBERS, 0, 1, -1, 10**20]
    parsed = cast("dict[str, list[object]]", _oracle(_printed({"x": values})))
    assert all(map(_same_number, parsed["x"], values)), parsed
    nan = cast("list[float]", _oracle(_printed([math.nan])))[0]
    assert isinstance(nan, float)
    assert math.isnan(nan)
    assert _printed({"a": 1.0, "b": 1}) == "a: 1.0\nb: 1\n"


def test_stringify_all_keeps_float_types():
    """(pyfect) ``stringify_all`` prints whole floats as floats too"""
    result = yaml.stringify_all([1.0, 1, {"x": 1e20}])
    assert isinstance(result, Ok)
    documents = [yaml.parse(text) for text in result.value.split("\n---\n")]
    assert all(map(_same_number, documents[:2], [1.0, 1]))
    assert _same_number(cast("dict[str, object]", documents[2])["x"], 1e20)


def _identical(found: object, expected: object) -> bool:
    """Equal with the same types all the way down, ``-0.0`` and ``nan`` included."""
    if type(found) is not type(expected):
        return False
    if isinstance(expected, float):
        found_float = cast("float", found)
        if math.isnan(expected):
            return math.isnan(found_float)
        return _same_number(found_float, expected)
    if isinstance(expected, list):
        found_list = cast("list[object]", found)
        expected_list = cast("list[object]", expected)
        return len(found_list) == len(expected_list) and all(
            map(_identical, found_list, expected_list)
        )
    if isinstance(expected, dict):
        found_dict = cast("dict[str, object]", found)
        expected_dict = cast("dict[str, object]", expected)
        return found_dict.keys() == expected_dict.keys() and all(
            _identical(found_dict[key], value) for key, value in expected_dict.items()
        )
    return found == expected


_TEXT = st.text(st.characters(codec="utf-8", exclude_categories=("Cs",)), max_size=12)
_SCALARS = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(10**30), max_value=10**30)
    | st.floats()
    | _TEXT
)
_VALUES = st.recursive(
    _SCALARS,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(_TEXT, inner, max_size=4),
    max_leaves=12,
)


@given(_VALUES)
@settings(max_examples=300, deadline=None)
def test_parse_reads_back_what_stringify_prints(value: object):
    """(pyfect) ``parse(stringify(value))`` is ``value``, with the same types"""
    assert _identical(_oracle(_printed(value)), value)
