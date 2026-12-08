"""Python values to block-style YAML (Effect's ``Yaml.stringify`` and
``Yaml.stringifyAll``).

A string prints plain when the YAML 1.2 core schema reads it back as the same
string, and double-quoted otherwise; a fixed list of spellings YAML 1.1 parsers
read as other types is quoted too. A multiline string prints as a literal block
scalar when its lines need no escaping. Printing fails with a ``PrintError``
naming the path of the value it cannot print.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Never, cast

from pyfect._js import int_text, js_number, trim
from pyfect._json_text import stringify as json_stringify
from pyfect._redaction import NO_FORM, json_form
from pyfect._stack import with_fresh_stack

MAX_DEPTH: Final = 1000
"""The most collections ``parse`` nests, counting empty ones; printing fails past it."""

DEPTH_ERROR: Final = f"YAML collections exceed the maximum nesting depth of {MAX_DEPTH}"

IMPLICIT_KEY_LIMIT: Final = 1024
"""YAML 1.2.2 §7.4.2: an implicit key fits in 1024 characters, quotes included."""


class PrintError(Exception):
    """A value ``stringify`` cannot print; the message ends with its path."""


# YAML 1.2.2 §10.3: the core schema's scalar spellings.
_CORE_NULL = re.compile(r"(?:null|Null|NULL|~)")
_CORE_BOOL = re.compile(r"(?:true|True|TRUE|false|False|FALSE)")
_CORE_NUMBER = re.compile(
    r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+"
    r"|[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
)
_CORE_FIRST: Final = frozenset("~nNtTfF+-.0123456789")
"""The characters a non-string core scalar can start with."""

# A closed list of YAML 1.1 spellings, quoted as a convenience for YAML 1.1
# readers; ``1:20`` and ``0b101``, for example, stay plain.
_LENIENT_WORD = re.compile(
    r"(?:null|~|true|false|y|n|yes|no|on|off|[-+]?\.inf|\.nan)", re.IGNORECASE
)
_LENIENT_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:(?:[Tt]|[ \t]+)[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]*)?"
    r"(?:[ \t]*(?:Z|[-+][0-9]{1,2}(?::[0-9]{2})?))?)?"
)
_LENIENT_NUMBER = re.compile(
    r"[-+]?(?:0x[0-9a-f]+|0o[0-7]+|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[-+]?[0-9]+)?)",
    re.IGNORECASE,
)
_LENIENT_FIRST: Final = _CORE_FIRST | frozenset("_yYoO")

_PLAIN_UNSAFE_START = re.compile(r"[,\[\]{}#&*!|>'\"%@`]|---|\.\.\.")
_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*", re.ASCII)

_ESCAPES: Final = {
    "\0": "\\0",
    "\x07": "\\a",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\v": "\\v",
    "\f": "\\f",
    "\r": "\\r",
    "\x1b": "\\e",
    '"': '\\"',
    "\\": "\\\\",
    "\x85": "\\N",
    "\u2028": "\\L",
    "\u2029": "\\P",
}


def _is_space(char: str) -> bool:
    """Whether JavaScript's ``\\s`` matches ``char``."""
    code = ord(char)
    return (
        code == 0x20
        or 0x09 <= code <= 0x0D
        or code in (0xA0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF)
        or 0x2000 <= code <= 0x200A
    )


def _is_non_printable(char: str) -> bool:
    """YAML 1.2 non-printables (§5.1), the byte order mark (§5.4), YAML 1.1's
    line and paragraph separators, and lone surrogates."""
    code = ord(char)
    return (
        (code < 0x20 and code not in (0x09, 0x0A, 0x0D))
        or 0x7F <= code <= 0x9F
        or code in (0x2028, 0x2029, 0xFEFF, 0xFFFE, 0xFFFF)
        or 0xD800 <= code <= 0xDFFF
    )


def _has_non_printable(text: str) -> bool:
    return any(_is_non_printable(char) for char in text)


def _is_core_non_string(text: str) -> bool:
    """Whether a plain ``text`` reads as something other than itself (YAML 1.2.2 §10.3.2)."""
    return (
        _CORE_NULL.fullmatch(text) is not None
        or _CORE_BOOL.fullmatch(text) is not None
        or _CORE_NUMBER.fullmatch(text) is not None
    )


def _is_lenient_non_string(text: str) -> bool:
    return (
        _LENIENT_WORD.fullmatch(text) is not None
        or _LENIENT_TIMESTAMP.fullmatch(text) is not None
        or _LENIENT_NUMBER.fullmatch(text.replace("_", "")) is not None
    )


def _is_plain_safe(text: str) -> bool:  # noqa: PLR0911
    if not text or trim(text) != text:
        return False
    # A ``---x`` is no document marker under §9.1.3, but js-yaml reads one.
    if _PLAIN_UNSAFE_START.match(text) is not None or _has_non_printable(text):
        return False
    if text[0] in "-?:" and (len(text) == 1 or _is_space(text[1])):
        return False
    for index, char in enumerate(text):
        if char in "\t\n\r":
            return False
        if char == ":":
            if index + 1 == len(text) or _is_space(text[index + 1]):
                return False
        elif char == "#" and index > 0 and _is_space(text[index - 1]):
            return False
    if text[0] not in _LENIENT_FIRST:
        return True
    return not _is_core_non_string(text) and not _is_lenient_non_string(text)


def _escape_code(code: int) -> str:
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def double_quote(text: str) -> str:
    out: list[str] = []
    for char in text:
        code = ord(char)
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif _is_non_printable(char):
            out.append(_escape_code(code))
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _single_line(text: str) -> str:
    return text if _is_plain_safe(text) else double_quote(text)


def _number(value: float) -> str:
    if isinstance(value, int):
        return int_text(value)
    if math.isnan(value):
        return ".nan"
    if math.isinf(value):
        return ".inf" if value > 0 else "-.inf"
    text = js_number(value)
    # JavaScript writes a whole float as an integer; a float stays a float here,
    # so ``parse`` reads it back as one (``-0.0`` included).
    if math.copysign(1.0, value) < 0 and value == 0.0:
        return "-0.0"
    return text if any(char in text for char in ".e") else f"{text}.0"


def _literal_block(text: str) -> tuple[str, list[str]] | None:
    """The header and lines of ``text`` as a literal block scalar, when its
    lines need no escaping and no surrounding whitespace kept."""
    body = text.rstrip("\n")
    if not body or "\r" in body or _has_non_printable(body):
        return None
    lines = body.split("\n")
    if any(trim(line) != line for line in lines):
        return None
    # Kept line breaks beyond the first are empty lines inside the scalar.
    trailing = len(text) - len(body)
    lines.extend([""] * max(trailing - 1, 0))
    return ("|-" if trailing == 0 else "|" if trailing == 1 else "|+"), lines


def _to_json(value: object) -> object:
    """``value``'s ``to_json`` form (``JSON.stringify``'s ``toJSON``), read once."""
    form = json_form(value)
    return value if form is NO_FORM else form


class _Printer:
    __slots__ = ("_ancestors", "_depth", "_root", "_step", "_trail", "lines")

    def __init__(self, step: int, root: str) -> None:
        self.lines: list[str] = []
        self._ancestors: set[int] = set()
        self._step = step
        self._root = root
        self._trail: list[str | int] = []
        self._depth = 0

    def _path(self) -> str:
        out = [self._root]
        for segment in self._trail:
            if isinstance(segment, int):
                out.append(f"[{segment}]")
            elif _IDENTIFIER.fullmatch(segment) is not None:
                out.append(f".{segment}")
            else:
                out.append(f"[{json_stringify(segment)}]")
        return "".join(out)

    def _fail(self, message: str) -> Never:
        raise PrintError(f"{message} at {self._path()}")

    def node(self, value: object, indentation: int, prefix: str) -> None:
        """Prints a value after ``prefix``: ``""`` at the root, ``"-"`` for an
        item, ``"key:"`` for a mapping entry."""
        if value is None:
            self._line(indentation, prefix, "null")
        elif isinstance(value, bool):
            self._line(indentation, prefix, "true" if value else "false")
        elif isinstance(value, (int, float)):
            self._line(indentation, prefix, _number(value))
        elif isinstance(value, str):
            self._scalar(value, indentation, prefix)
        elif isinstance(value, (list, tuple, dict)):
            collection = cast("Sequence[object] | Mapping[object, object]", value)
            if id(collection) in self._ancestors:
                self._fail("Circular reference")
            # Empty collections count too, as in ``parse``.
            if self._depth == MAX_DEPTH:
                self._fail(DEPTH_ERROR)
            self._depth += 1
            with_fresh_stack(lambda: self._collection(collection, indentation, prefix))
            self._depth -= 1
        else:
            self._fail(f"Cannot print a {type(value).__name__} instance without to_json")

    def _collection(
        self, value: Sequence[object] | Mapping[object, object], indentation: int, prefix: str
    ) -> None:
        if isinstance(value, Mapping):
            return self._mapping(value, indentation, prefix)
        if not value:
            return self._line(indentation, prefix, "[]")
        self._ancestors.add(id(value))
        column = indentation if prefix == "" else indentation + self._step
        if prefix:
            self._line(indentation, prefix, "")
        # A snapshot, so a to_json that extends the list cannot extend the output.
        for index, item in enumerate(tuple(value)):
            self._trail.append(index)
            self.node(_to_json(item), column, "-")
            self._trail.pop()
        self._ancestors.discard(id(value))
        return None

    def _mapping(self, value: Mapping[object, object], indentation: int, prefix: str) -> None:
        self._ancestors.add(id(value))
        # A mapping starts on its sequence dash's line, aligned with its first key.
        item = prefix == "-"
        column = (
            indentation if prefix == "" else indentation + 2 if item else indentation + self._step
        )
        start = len(self.lines)
        for key, entry in tuple(value.items()):
            if not isinstance(key, str):
                self._fail(f"Cannot print a mapping key of type {type(key).__name__}")
            # The header waits for the first entry, so a mapping without one is ``{}``.
            if len(self.lines) == start and not item and prefix:
                self._line(indentation, prefix, "")
            printed = self._key(key)
            self._trail.append(key)
            self.node(_to_json(entry), column, f"{printed}:")
            self._trail.pop()
        self._ancestors.discard(id(value))
        if len(self.lines) == start:
            return self._line(indentation, prefix, "{}")
        if item:
            self.lines[start] = " " * indentation + "- " + self.lines[start][column:]
        return None

    def _key(self, key: str) -> str:
        # The unquoted merge key would merge when parsed, so it is always quoted.
        printed = double_quote(key) if key == "<<" else _single_line(key)
        if len(printed) > IMPLICIT_KEY_LIMIT:
            self._fail(
                f"Cannot print a mapping key of {len(printed)} characters "
                f"(implicit keys are limited to {IMPLICIT_KEY_LIMIT})"
            )
        return printed

    def _scalar(self, text: str, indentation: int, prefix: str) -> None:
        block = _literal_block(text) if "\n" in text else None
        if block is None:
            return self._line(indentation, prefix, _single_line(text))
        header, lines = block
        self._line(indentation, prefix, header)
        indent = " " * (indentation + self._step)
        self.lines.extend(indent + line if line else "" for line in lines)
        return None

    def _line(self, indentation: int, prefix: str, text: str) -> None:
        content = text if prefix == "" else prefix if text == "" else f"{prefix} {text}"
        self.lines.append(" " * indentation + content)


def indent_step(indent: object) -> int:
    if type(indent) is not int or indent < 1:
        raise PrintError(f"Indent must be a positive integer, got {indent!r}")
    return indent


def print_document(value: object, path: str, step: int) -> str:
    printer = _Printer(step, path)
    printer.node(_to_json(value), 0, "")
    return "\n".join(printer.lines) + "\n"


def print_stream(values: object, step: int) -> str:
    # Only an iterable: an object with just ``__getitem__`` is no stream.
    if not isinstance(values, Iterable):
        raise PrintError(f"Cannot print a {type(values).__name__} as a document stream")
    documents: list[str] = []
    for value in cast("Iterable[object]", values):
        documents.append(print_document(value, f"value[{len(documents)}]", step))
    return "---\n".join(documents)
