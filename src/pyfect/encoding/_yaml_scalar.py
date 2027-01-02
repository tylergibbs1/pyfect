"""YAML scalars and what ``parse`` and ``stringify`` share about them: the YAML 1.2 core
schema, which ``parse`` resolves plain text by and ``stringify`` quotes strings by, the core
tags, and the limits (Effect's ``encoding/Yaml``)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Final, Never, cast

from pyfect._js import js_number

type Fail = Callable[[str], Never]
"""Raises the ``ValueError`` of a message, with the place it is about."""

MAX_INTEGER_DIGITS = 1000
"""The most significant digits of an integer ``parse`` reads (decimal, hexadecimal or
octal); a longer one fails the parse, as converting it costs superlinear time."""

MAX_DEPTH: Final = 1000
"""The most collections ``parse`` and ``stringify`` nest, counting empty ones."""

DEPTH_ERROR: Final = f"YAML collections exceed the maximum nesting depth of {MAX_DEPTH}"

# YAML 1.2.2 §10.3: the core schema's scalar spellings.
_NULLS: Final = frozenset(("null", "Null", "NULL", "~"))
_BOOLS: Final = {
    "true": True,
    "True": True,
    "TRUE": True,
    "false": False,
    "False": False,
    "FALSE": False,
}
_NON_FINITE: Final = {
    **{f"{sign}{word}": math.inf for sign in ("", "+") for word in (".inf", ".Inf", ".INF")},
    **{f"-{word}": -math.inf for word in (".inf", ".Inf", ".INF")},
    **dict.fromkeys((".nan", ".NaN", ".NAN"), math.nan),
}
_INT = re.compile(r"[-+]?[0-9]+")
_OCTAL = re.compile(r"0o[0-7]+")
_HEX = re.compile(r"0x[0-9a-fA-F]+")
# The fraction is optional, so ``1`` is a float too.
_FLOAT = re.compile(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?")

CORE_FIRST: Final = frozenset("~nNtTfF+-.0123456789")
"""The characters a scalar that is not a string can start with."""


def is_core_string(text: str) -> bool:
    """Whether a plain ``text`` reads as itself (YAML 1.2.2 §10.3.2)."""
    return not (
        text in _NULLS
        or text in _BOOLS
        or text in _NON_FINITE
        or any(pattern.fullmatch(text) for pattern in (_FLOAT, _OCTAL, _HEX))
    )


def _radix_int(sign: int, digits: str, radix: int) -> int:
    """The integer ``digits`` in ``radix``; ``ValueError`` past ``MAX_INTEGER_DIGITS``
    significant digits, as an int that long costs superlinear time to convert and to
    print, and a key is printed while parsing."""
    significant = digits.lstrip("0")
    if len(significant) > MAX_INTEGER_DIGITS:
        raise ValueError(f"YAML integer has more than {MAX_INTEGER_DIGITS} digits")
    return sign * int(significant or "0", radix)


def _core_int(text: str) -> int | None:
    if _INT.fullmatch(text):
        return _radix_int(-1 if text[0] == "-" else 1, text.lstrip("+-"), 10)
    if _OCTAL.fullmatch(text):
        return _radix_int(1, text[2:], 8)
    if _HEX.fullmatch(text):
        return _radix_int(1, text[2:], 16)
    return None


def _core_float(text: str) -> float | None:
    return float(text) if _FLOAT.fullmatch(text) else _NON_FINITE.get(text)


def resolve_plain(text: str) -> object:
    """A plain scalar's value: the first core type that spells it, else the text."""
    if not text or text in _NULLS:
        return None
    if text[0] not in CORE_FIRST:
        return text
    if text in _BOOLS:
        return _BOOLS[text]
    integer = _core_int(text)
    if integer is not None:
        return integer
    number = _core_float(text)
    return text if number is None else number


_TAG = re.compile(r"!(?:<[^>]*>?|[^ \t\n,\[\]{}]*)")
"""A tag; a verbatim one (``!<...>``) may contain ``,``, so it is read whole."""
_CORE_TAGS: Final = ("!!str", "!!int", "!!float", "!!bool", "!!null", "!!seq", "!!map")


_TAGGED: Final[dict[str, Callable[[str], bool | float | None]]] = {
    "!!bool": _BOOLS.get,
    "!!int": _core_int,
    "!!float": _core_float,
}
"""How a scalar tag reads its text; ``None`` when the text does not match it."""


def read_tag(text: str, fail: Fail) -> str:
    """The tag at the start of ``text``, which must be a core tag."""
    found = _TAG.match(text)
    tag = "" if found is None else found.group()
    if tag not in _CORE_TAGS:
        fail(
            f"Unsupported YAML tag '{tag}', only the core tags {', '.join(_CORE_TAGS)} "
            "are supported"
        )
    return tag


def resolve_tag(tag: str, value: object, plain: str | None, fail: Fail) -> object:
    """``value`` as its core ``tag`` reads it. A scalar tag reads the scalar's text, so
    ``!!str 0x10`` is ``"0x10"`` and ``!!int "42"`` is ``42``: ``plain`` is the text of a plain
    scalar; a quoted or block scalar is already its text, and an empty node is ``""``."""
    if tag in ("!!seq", "!!map"):
        if isinstance(value, list if tag == "!!seq" else dict):
            return cast("object", value)
        fail(f"Node does not match the YAML tag {tag}")
    if isinstance(value, (list, dict)):
        fail(f"A collection does not match the YAML tag {tag}")
    text = plain if plain is not None else value if isinstance(value, str) else ""
    if tag == "!!str":
        return text
    if tag == "!!null" and (text == "" or text in _NULLS):
        return None
    found = _TAGGED[tag](text) if tag in _TAGGED else None
    if found is None:
        fail(f"Scalar '{text}' does not match the YAML tag {tag}")
    return found


_HEX_DIGITS = {length: re.compile(f"[0-9A-Fa-f]{{{length}}}") for length in (2, 4, 8)}
_LAST_CODE_POINT: Final = 0x10FFFF

_ESCAPES: Final = {
    "0": "\0",
    "a": "\x07",
    "b": "\b",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\u0085",
    "_": "\u00a0",
    "L": "\u2028",
    "P": "\u2029",
}


def _parse_double_quoted(text: str) -> str:
    if not text.endswith('"') or len(text) < 2:
        raise ValueError("Unterminated double-quoted YAML string")
    if "\\" not in text:
        return text[1:-1]
    output: list[str] = []
    surrogates = False
    index = 1
    while index < len(text) - 1:
        character = text[index]
        if character != "\\":
            output.append(character)
            index += 1
            continue
        index += 1
        escape = text[index]
        if escape in _ESCAPES:
            output.append(_ESCAPES[escape])
        elif escape in "xuU":
            length = 2 if escape == "x" else 4 if escape == "u" else 8
            digits = text[index + 1 : index + 1 + length]
            if not _HEX_DIGITS[length].fullmatch(digits):
                raise ValueError("Invalid unicode escape in YAML string")
            code = int(digits, 16)
            if code > _LAST_CODE_POINT:
                raise ValueError(f"Invalid code point {code}")
            surrogates = surrogates or 0xD800 <= code <= 0xDFFF
            output.append(chr(code))
            index += length
        else:
            raise ValueError(f"Invalid YAML escape '\\{escape}'")
        index += 1
    joined = "".join(output)
    if not surrogates:
        return joined
    # Two escapes of a surrogate pair are one character, as in a JavaScript string.
    return joined.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def parse_scalar(text: str) -> object:
    """The value of a scalar's source, folded to one line: plain, or with its quotes."""
    value = text.strip(" \t\n")
    if value.startswith('"') and value.endswith('"'):
        return _parse_double_quoted(value)
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    return resolve_plain(value)


def parse_key(text: str) -> str:
    """The key a scalar's source gives: its value as JavaScript's ``String`` writes it."""
    value = parse_scalar(text)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return js_number(value)
    return str(value)
