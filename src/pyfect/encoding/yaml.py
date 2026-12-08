"""YAML text to Python values and back (Effect's ``encoding/Yaml``, based on
the ``yaml`` 2.9.0 package).

``stringify`` and ``stringify_all`` print values as block-style YAML that
``parse`` reads back as the same values; the rest of this note is about
``parse``.

A document: block and flow collections (with single ``key: value`` pairs in
flow sequences and flow keys without values), compact nested block sequences
(``- - value``), indentless sequence values, multiline plain and quoted
scalars, block scalars, anchors and aliases, YAML 1.1 merge keys (an unquoted
``<<`` merges a mapping or a list of mappings; explicit keys win over merged
ones, earlier sources over later ones), with the YAML 1.2 core schema
(``null`` / ``~``, booleans, ints including ``0x`` and ``0o``, floats,
``.inf``, ``.nan``; dates stay strings). Unlike YAML 1.2, a multiline flow
collection's closing bracket may sit at its parent's indentation. ``parse``
reads one document, ``parse_all`` a stream of them separated by ``---`` and
``...``, each with its own anchors.

Not supported: explicit keys, recursive aliases, and (until pyfect 0.8.0,
which follows Effect 4.2 there) tags, which stay text, and directives, which
are skipped. Mapping keys are strings.
Malformed or unsupported text raises ``ValueError`` (``parse``) or is an
``EncodingError`` (``parse_all``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Never, cast

from pyfect._binary_codecs import EncodingError
from pyfect._js import js_number
from pyfect._nesting import parse_nested
from pyfect._stack import with_fresh_stack
from pyfect.encoding import _yaml_print
from pyfect.result import Err, Ok, Result

type _Record = dict[str, object]

MAX_INTEGER_DIGITS = 1000
"""The most significant digits of an integer ``parse`` reads (decimal, hexadecimal or
octal); a longer one raises ``ValueError``, as converting it costs superlinear time."""

_BLANKS = " \t"
"""YAML's white space (YAML 1.2.2 §5.5): NBSP, U+2028 and the rest of JavaScript's and
Python's white space are content."""
_SEPARATION = " \t\n"
"""White space and the line breaks that also separate tokens in a flow collection."""
_IS_SPACE = re.compile("[ \t\n]")
_ANCHOR_NAME_END = re.compile(r"[ \t\n,\[\]{}]")
_ALIAS_END = re.compile(r"[,\]} \t\n]")
_FLOW_SCALAR_END = re.compile(r"[,\]}]")
_KEY_WITHOUT_VALUE = re.compile(r"[\[\]{}:]")
"""What a plain flow key without a value cannot hold: a flow indicator, or the ``:`` of a
JSON-like pair (``{a:1}``)."""
_OPEN_BRACKET = re.compile(r"[\[{]")
_CLOSE_BRACKET = re.compile(r"[\]}]")
_NULL = re.compile(r"(?:null|~)", re.IGNORECASE)
_TRUE = re.compile("true", re.IGNORECASE)
_FALSE = re.compile("false", re.IGNORECASE)
_INFINITY = re.compile(r"[+-]?\.inf", re.IGNORECASE)
_NAN = re.compile(r"\.nan", re.IGNORECASE)
_HEX = re.compile(r"[+-]?0x[0-9a-f]+", re.IGNORECASE)
_OCTAL = re.compile(r"[+-]?0o[0-7]+", re.IGNORECASE)
_INT = re.compile(r"[+-]?(?:0|[1-9][0-9]*)")
_FLOAT = re.compile(
    r"[+-]?(?:(?:0|[1-9][0-9]*)?\.[0-9]+|(?:[0-9]+|(?:0|[1-9][0-9]*)\.[0-9]*)[eE][+-]?[0-9]+)"
)
_NODE_ANCHOR = re.compile(r"&([^ \t\n,\[\]{}]+)(?:[ \t]+(.*))?", re.DOTALL)
_BLOCK_INDICATOR = re.compile(r"[|>](?:[1-9]?[+-]?|[+-]?[1-9]?)")
_COLON_SPACE = re.compile(r":(?:[ \t]|\Z)")
_DOCUMENT_MARKER = re.compile(r"(?:---|\.\.\.)(?:[ \t]|\Z)")
_CONTINUATION_COMMENT = re.compile(r"(?:^|[ \t])#")
_COMMENT_AFTER_QUOTE = re.compile(r"[ \t]+#")
_NOT_SPACE = re.compile("[^ ]")
_HEX_DIGITS = {length: re.compile(f"[0-9A-Fa-f]{{{length}}}") for length in (2, 4, 8)}

_ESCAPES = {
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


@dataclass(frozen=True, slots=True)
class _Line:
    raw: str
    text: str
    indent: int
    number: int
    tab_indent: bool


def _trim(text: str) -> str:
    return text.strip(_SEPARATION)


def _trim_start(text: str) -> str:
    return text.lstrip(_BLANKS)


def _trim_end(text: str) -> str:
    return text.rstrip(_BLANKS)


def _is_space(character: str) -> bool:
    return character != "" and _IS_SPACE.fullmatch(character) is not None


def _closing_quote(text: str, quote: str, start: int) -> int:
    index = start
    while index < len(text):
        character = text[index]
        if quote == '"' and character == "\\":
            index += 1
        elif character == quote:
            if quote == "'" and text[index + 1 : index + 2] == quote:
                index += 1
            else:
                return index
        index += 1
    return -1


def _find_indicator(  # noqa: PLR0912
    text: str, indicator: str, depth: int = 0, *, token_start: bool = True
) -> int:
    """Where ``indicator`` (``:`` or ``#``) is outside quotes and, for
    ``:``, outside flow collections; ``depth`` collections are already open.
    Without ``token_start``, ``text`` continues a plain scalar, so a quote
    at its start is text."""
    index = 0
    while index < len(text):
        character = text[index]
        following = text[index + 1 : index + 2]
        if token_start and character in "'\"":
            index = _closing_quote(text, character, index + 1)
            if index == -1:
                return -1
            token_start = False
        elif token_start and character == "&":
            while index + 1 < len(text) and not _ANCHOR_NAME_END.match(text[index + 1]):
                index += 1
        elif character == "#" and (index == 0 or _is_space(text[index - 1])):
            return index if indicator == "#" else -1
        elif token_start and character in "[{":
            depth += 1
        elif depth > 0 and character in "]}":
            depth -= 1
            token_start = False
        elif depth > 0 and character == ",":
            token_start = True
        elif character == ":" and (depth > 0 or following == "" or _is_space(following)):
            if depth == 0 and indicator == ":":
                return index
            token_start = True
        elif token_start and character == "-" and _is_space(following):
            pass
        elif not _is_space(character):
            token_start = False
        index += 1
    return -1


def _strip_comment(text: str, depth: int = 0, *, token_start: bool = True) -> str:
    index = _find_indicator(text, "#", depth, token_start=token_start)
    return text if index == -1 else _trim_end(text[:index])


def _mapping_separator(text: str) -> int:
    return _find_indicator(text, ":")


def _is_sequence_entry(text: str) -> bool:
    """A ``-`` that a space, a tab or the end of the line follows (YAML 1.2.2 §§6.2, 8.2.1)."""
    return text == "-" or text.startswith(("- ", "-\t"))


def _fold_line_break(blank_lines: int) -> str:
    return " " if blank_lines == 0 else "\n" * blank_lines


def _fold_flow_lines(text: str) -> str:
    """Folds the line breaks of a multiline plain flow scalar: blanks around
    a break go, and blank lines between two lines become line breaks."""
    lines = text.split("\n")
    output = lines[0].rstrip(_BLANKS)
    blank_lines = 0
    for index in range(1, len(lines)):
        last = index == len(lines) - 1
        body = lines[index].lstrip(_BLANKS)
        body = body if last else body.rstrip(_BLANKS)
        if body == "" and not last:
            blank_lines += 1
            continue
        output += _fold_line_break(blank_lines) + body
        blank_lines = 0
    return output


def _ends_with_escape(text: str) -> bool:
    return (len(text) - len(text.rstrip("\\"))) % 2 == 1


def _trim_folded_end(line: str, quote: str) -> str:
    """Escaped trailing spaces are content, not folding whitespace."""
    end = len(line.rstrip(_BLANKS))
    if end == len(line):
        return line
    escaped = quote == '"' and _ends_with_escape(line[:end])
    return line[: end + (1 if escaped else 0)]


def _fold_quoted(lines: list[str], quote: str) -> str:
    """A quoted scalar's source from its lines, the first from its opening quote and the
    last through its closing one, with each line break folded as a block value's are."""
    output: list[str] = []
    current = lines[0]
    index = 1
    while index < len(lines):
        if quote == '"' and _ends_with_escape(current):
            output.append(current[:-1])
        else:
            blank_lines = 0
            while index < len(lines) - 1 and not _trim(lines[index]):
                blank_lines += 1
                index += 1
            output.append(_trim_folded_end(current, quote) + _fold_line_break(blank_lines))
        current = _trim_start(lines[index])
        index += 1
    output.append(current)
    return "".join(output)


def _parse_double_quoted(text: str) -> str:
    if not text.endswith('"') or len(text) < 2:
        raise ValueError("Unterminated double-quoted YAML string")
    output: list[str] = []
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
            output.append(chr(int(digits, 16)))
            index += length
        else:
            raise ValueError(f"Invalid YAML escape '\\{escape}'")
        index += 1
    return "".join(output)


def _parse_scalar(text: str) -> object:  # noqa: PLR0911 - one return per scalar kind
    value = _trim(text)
    if not value:
        return None
    if value.startswith('"') and value.endswith('"'):
        return _parse_double_quoted(value)
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if _NULL.fullmatch(value):
        return None
    if _TRUE.fullmatch(value):
        return True
    if _FALSE.fullmatch(value):
        return False
    if _INFINITY.fullmatch(value):
        return -math.inf if value[0] == "-" else math.inf
    if _NAN.fullmatch(value):
        return math.nan
    normalized = value.replace("_", "")
    sign = -1 if normalized.startswith("-") else 1
    if _HEX.fullmatch(normalized):
        return _radix_int(sign, normalized.lstrip("+-")[2:], 16)
    if _OCTAL.fullmatch(normalized):
        return _radix_int(sign, normalized.lstrip("+-")[2:], 8)
    if _INT.fullmatch(normalized):
        return _radix_int(sign, normalized.lstrip("+-"), 10)
    if _FLOAT.fullmatch(normalized):
        return float(normalized)
    return value


def _radix_int(sign: int, digits: str, radix: int) -> int:
    """The integer ``digits`` in ``radix``; ``ValueError`` past ``MAX_INTEGER_DIGITS``
    significant digits, as an int that long costs superlinear time to convert and to
    print, and a key is printed while parsing."""
    significant = digits.lstrip("0")
    if len(significant) > MAX_INTEGER_DIGITS:
        raise ValueError(f"YAML integer has more than {MAX_INTEGER_DIGITS} digits")
    return sign * int(significant or "0", radix)


def _key_text(value: object) -> str:
    """A parsed key as JavaScript's ``String`` writes it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return js_number(value)
    return str(value)


def _parse_key(text: str) -> str:
    return _key_text(_parse_scalar(text))


class _MappingBuilder:
    """A mapping with YAML 1.1 merge keys: explicit keys take precedence over
    merged ones, and earlier merge sources over later ones."""

    __slots__ = ("_merged", "output")

    def __init__(self) -> None:
        self.output: _Record = {}
        # Keys the merge key added, which an explicit key may still override.
        self._merged: set[str] | None = None

    def set(self, key: str, value: object, fail: Callable[[str], Never]) -> None:
        if key in self.output:
            if self._merged is None or key not in self._merged:
                fail(f"Duplicate key '{key}'")
            self._merged.discard(key)
        self.output[key] = value

    def merge(self, value: object, fail: Callable[[str], Never]) -> None:
        if self._merged is not None:
            fail("Duplicate key '<<'")
        merged: set[str] = set()
        self._merged = merged
        sources = cast("list[object]", value) if isinstance(value, list) else [value]
        for source in sources:
            if not isinstance(source, dict):
                fail("Merge key values must be mappings")
            for key, item in cast("_Record", source).items():
                if key not in self.output:
                    self.output[key] = item
                    merged.add(key)


def _fold_block(content: list[str]) -> str:
    """A folded (``>``) block scalar's lines joined: a single break becomes a
    space except around more-indented lines; blank lines are kept."""
    output = ""
    blank_lines = 0
    previous_more_indented: bool | None = None
    for line in content:
        if not line:
            blank_lines += 1
            continue
        more_indented = line.startswith((" ", "\t"))
        hard_break = more_indented or previous_more_indented is True
        if previous_more_indented is None:
            output += "\n" * blank_lines
        elif blank_lines == 0:
            output += "\n" if hard_break else " "
        else:
            output += "\n" * (blank_lines + (1 if hard_break else 0))
        output += line
        blank_lines = 0
        previous_more_indented = more_indented
    return output


class _Continuation(Enum):
    """What the next line of a flow collection continues, which decides how it is read."""

    TOKEN = "token"
    """Anything but the two below: its comment is stripped."""
    PLAIN = "plain"
    """A plain scalar: a quote at its start is text, so a comment after it still ends it."""
    QUOTED = "quoted"
    """A quoted scalar: the line is read raw, and must be more indented than the parent."""


class _PlainEnd(Enum):
    """Where a plain scalar in a flow collection ends, besides a ``:`` that separates a pair:
    the characters that end it."""

    PAIR_COLON = ",]}"
    KEY = ",}"


class _FlowParser:
    def __init__(
        self,
        text: str,
        anchors: dict[str, object],
        next_line: Callable[[int, _Continuation], str | None],
    ) -> None:
        # The line being read: lines already read are dropped (``_dropped`` counts their
        # characters), so a collection over many lines is not copied once per line.
        self._input = text
        self._dropped = 0
        self._anchors = anchors
        self._next_line = next_line
        self._index = 0
        self._depth = 0
        # The pieces of the token ``_read_until`` is reading, from lines already dropped
        self._token: list[str] | None = None
        self._token_start = 0
        # Whether the token being read is a plain scalar
        self._plain = False

    @property
    def held(self) -> int:
        """Characters of input held: the line being read."""
        return len(self._input)

    def parse(self) -> object:
        value = self._value()
        self._skip_whitespace()
        if self._index != len(self._input):
            self._fail("Unexpected flow collection content")
        return value

    def _value(self) -> object:
        self._skip_whitespace()
        character = self._peek()
        if character in ("[", "{"):
            self._depth += 1
            collection = with_fresh_stack(self._sequence if character == "[" else self._mapping)
            self._depth -= 1
            return collection
        if character in ('"', "'"):
            return _parse_scalar(self._read_quoted(character))
        if character == "*":
            self._index += 1
            name = self._read_until(_ALIAS_END)
            if name not in self._anchors:
                self._fail(f"Unknown alias '*{name}'")
            return self._anchors[name]
        if character == "&":
            self._index += 1
            name = self._read_until(_ANCHOR_NAME_END)
            if name == "" or _OPEN_BRACKET.match(self._peek()):
                self._fail("Invalid anchor")
            self._skip_whitespace()
            if self._peek() == "&":
                self._fail("Multiple anchors on one node")
            value = self._value()
            self._anchors[name] = value
            return value
        return _parse_scalar(
            _trim(_fold_flow_lines(self._read_until(_FLOW_SCALAR_END, plain=True)))
        )

    def _close(self, bracket: str) -> bool:
        self._skip_whitespace()
        if self._peek() == bracket:
            self._index += 1
            return True
        return False

    def _sequence(self) -> list[object]:
        self._expect("[")
        output: list[object] = []
        if self._close("]"):
            return output
        while True:
            output.append(self._sequence_entry())
            if self._close("]"):
                return output
            self._expect(",")
            if self._close("]"):
                return output

    def _sequence_entry(self) -> object:
        """A value, or a single ``key: value`` pair read as a one-entry mapping (YAML 1.2.2
        §7.4.1): a quoted scalar followed by ``:``, or a plain one ending at a ``:`` that
        white space, a line break or a flow indicator follows."""
        self._skip_whitespace()
        character = self._peek()
        if character in ('"', "'"):
            text = self._read_quoted(character)
            self._skip_whitespace()
            if self._peek() != ":":
                return _parse_scalar(text)
            key, quoted = _parse_key(text), True
        elif character == "" or character in "[{*&":
            return self._value()
        else:
            key, at_colon = self._read_plain(_PlainEnd.PAIR_COLON)
            if not at_colon:
                return _parse_scalar(key)
            quoted = False
        mapping = _MappingBuilder()
        self._entry_value(mapping, key, quoted)
        return mapping.output

    def _mapping(self) -> _Record:
        self._expect("{")
        mapping = _MappingBuilder()
        if self._close("}"):
            return mapping.output
        while True:
            self._skip_whitespace()
            key, quoted = self._key()
            self._entry_value(mapping, key, quoted)
            if self._close("}"):
                return mapping.output
            self._expect(",")
            if self._close("}"):
                return mapping.output

    def _entry_value(self, mapping: _MappingBuilder, key: str, quoted: bool) -> None:
        """The value after ``key``; a key followed by ``,`` or the end of the collection has
        an empty one (YAML 1.2.2 §7.4)."""
        self._skip_whitespace()
        if self._peek() in (",", "}", "]"):
            if not quoted and (key == "" or _KEY_WITHOUT_VALUE.search(key)):
                self._fail("Expected ':'")
            value = None
        else:
            self._expect(":")
            value = self._value()
        if not quoted and key == "<<":
            mapping.merge(value, self._fail)
        else:
            # A plain key converts as a block key does (``0x10`` is ``"16"``).
            mapping.set(key if quoted else _parse_key(key), value, self._fail)

    def _key(self) -> tuple[str, bool]:
        """A mapping key and whether it was quoted."""
        self._skip_whitespace()
        character = self._peek()
        if character in ('"', "'"):
            return _parse_key(self._read_quoted(character)), True
        return self._read_plain(_PlainEnd.KEY)[0], False

    def _read_plain(self, end: _PlainEnd) -> tuple[str, bool]:
        """A plain scalar's text, folded and trimmed, and whether a ``:`` ended it.

        It ends at ``,``, ``]`` or ``}`` (a key only at ``,`` or ``}``), or at a ``:`` that
        white space, a line break or a flow indicator follows. A key also ends at its first
        ``:`` when that starts a JSON-like value, as pyfect 0.7 reads ``{a:1}``: one directly
        before a flow collection or a quote, or with no ending ``:`` after it on its line."""
        pieces: list[str] = []
        self._token, self._token_start = pieces, self._index
        self._plain = True
        at_colon = False
        first_colon = end is _PlainEnd.KEY
        while True:
            character = self._peek()
            if character == "" or character in end.value:
                break
            if character == ":":
                if self._separates(self._index + 1) or (
                    first_colon and self._json_value_follows(self._index + 1)
                ):
                    at_colon = True
                    break
                first_colon = False
            self._index += 1
        self._token, self._plain = None, False
        pieces.append(self._input[self._token_start : self._index])
        return _trim(_fold_flow_lines("".join(pieces))), at_colon

    def _separates(self, index: int) -> bool:
        following = self._input[index : index + 1]
        return following == "" or following in ",]}" or _is_space(following)

    def _json_value_follows(self, index: int) -> bool:
        if self._input[index : index + 1] in ("[", "{", '"', "'"):
            return True
        while index < len(self._input) and self._input[index] not in ",}[{":
            if self._input[index] == ":" and self._separates(index + 1):
                return False
            index += 1
        return True

    def _read_quoted(self, quote: str) -> str:
        """A quoted scalar's source, its line breaks folded (YAML 1.2.2 §7.3), one line at a
        time: the rest of its closing line becomes the line being read, comment stripped."""
        start = self._index
        end = _closing_quote(self._input, quote, start + 1)
        if end != -1:
            self._index = end + 1
            return self._input[start : self._index]
        lines = [self._input[start:]]
        while True:
            line = self._next_line(self._depth, _Continuation.QUOTED) if self._depth else None
            if line is None:
                self._fail("Unterminated quoted scalar")
            self._dropped += len(self._input) + 1
            end = _closing_quote(line, quote, 0)
            if end != -1:
                break
            self._input = line
            lines.append(line)
        lines.append(line[: end + 1])
        rest = line[end + 1 :]
        self._input = line[: end + 1] + (
            rest if rest.startswith("#") else _strip_comment(rest, self._depth)
        )
        self._index = end + 1
        return _fold_quoted(lines, quote)

    def _read_until(self, stop: re.Pattern[str], *, plain: bool = False) -> str:
        pieces: list[str] = []
        self._token, self._token_start = pieces, self._index
        self._plain = plain
        while not stop.match(self._peek()) and self._index < len(self._input):
            self._index += 1
        self._token, self._plain = None, False
        pieces.append(self._input[self._token_start : self._index])
        return "".join(pieces)

    def _skip_whitespace(self) -> None:
        while _is_space(self._peek()):
            self._index += 1

    def _expect(self, character: str) -> None:
        if self._peek() != character:
            self._fail(f"Expected '{character}'")
        self._index += 1

    def _peek(self) -> str:
        # Inside a collection, the end of the line continues on the next line.
        if self._index == len(self._input) and self._depth > 0:
            continuation = _Continuation.PLAIN if self._plain else _Continuation.TOKEN
            line = self._next_line(self._depth, continuation)
            if line is not None:
                if self._token is not None:
                    self._token.append(self._input[self._token_start :])
                    self._token_start = 0
                self._dropped += len(self._input)
                self._input = f"\n{line}"
                self._index = 0
        return self._input[self._index : self._index + 1]

    def _fail(self, message: str) -> Never:
        raise ValueError(f"{message} at flow offset {self._dropped + self._index}")


class _Parser:
    """One document's lines to its value; anchors are scoped to the document."""

    def __init__(self, lines: list[_Line]) -> None:
        self._lines = lines
        self._index = 0
        self._anchors: dict[str, object] = {}

    def _line(self, index: int) -> _Line | None:
        return self._lines[index] if 0 <= index < len(self._lines) else None

    def parse(self) -> object:
        self._skip_ignored()
        if self._index >= len(self._lines):
            return None
        # The root's parent is above the first column, wherever the root starts.
        value = self._node(self._lines[self._index].indent, -1)
        self._skip_ignored()
        if self._index < len(self._lines):
            self._fail(self._lines[self._index], "Unexpected content")
        return value

    def _node(self, indent: int, parent_indent: int | None = None) -> object:
        parent = indent - 1 if parent_indent is None else parent_indent
        self._skip_ignored()
        line = self._line(self._index)
        if line is None:
            return None
        if line.indent != indent:
            self._fail(line, f"Expected indentation of {indent} spaces")
        if _is_sequence_entry(line.text):
            return with_fresh_stack(lambda: self._sequence(indent))
        if _mapping_separator(line.text) != -1:
            return with_fresh_stack(lambda: self._mapping(indent))
        self._index += 1
        return self._node_value(line.text, parent)

    def _mapping(self, indent: int, mapping: _MappingBuilder | None = None) -> _Record:
        builder = _MappingBuilder() if mapping is None else mapping
        while True:
            self._skip_ignored()
            line = self._line(self._index)
            if line is None or line.indent < indent:
                return builder.output
            if line.indent > indent:
                self._fail(line, f"Unexpected indentation of {line.indent} spaces")
            separator = _mapping_separator(line.text)
            if separator == -1:
                return builder.output
            self._index += 1
            self._mapping_entry(builder, line.text, separator, indent, line)

    def _mapping_entry(
        self, mapping: _MappingBuilder, text: str, separator: int, indent: int, line: _Line
    ) -> None:
        raw_key = _trim(text[:separator])
        raw_value = _trim_start(text[separator + 1 :])
        value = self._node_value(raw_value, indent, allow_indentless=True)

        def fail(message: str) -> Never:
            self._fail(line, message)

        if raw_key == "<<":
            mapping.merge(value, fail)
        else:
            mapping.set(_parse_key(raw_key), value, fail)

    def _sequence(self, indent: int, first: tuple[_Line, int] | None = None) -> list[object]:
        """The block sequence at ``indent``; ``first`` is a line and the column of an entry
        that shares the line with the dash of an enclosing entry (``- - value``)."""
        output: list[object] = []
        if first is not None:
            self._sequence_entry(output, *first, indent)
        while True:
            self._skip_ignored()
            line = self._line(self._index)
            if line is None or line.indent < indent:
                return output
            if line.indent > indent:
                self._fail(line, f"Unexpected indentation of {line.indent} spaces")
            if not _is_sequence_entry(line.text):
                return output
            self._index += 1
            self._sequence_entry(output, line, 0, indent)

    def _sequence_entry(self, output: list[object], line: _Line, dash: int, indent: int) -> None:
        """The entry whose dash is at ``dash`` in ``line.text``, at ``indent``. A compact
        collection after the dash is indented to its first character, which may sit more
        than one space after the dash."""
        text = line.text
        start = dash + 1
        while _is_space(text[start : start + 1]):
            start += 1
        offset = start - dash
        if _is_sequence_entry(text[start : start + 2]):
            if "\t" in text[dash + 1 : start]:
                self._fail(line, "Tabs cannot be used for YAML indentation")
            output.append(with_fresh_stack(lambda: self._sequence(indent + offset, (line, start))))
            return
        item = text[start:]
        separator = _mapping_separator(item)
        if separator == -1:
            output.append(self._node_value(item, indent))
            return
        if "\t" in text[dash + 1 : start]:
            self._fail(line, "Tabs cannot be used for YAML indentation")
        mapping = _MappingBuilder()
        self._mapping_entry(mapping, item, separator, indent + offset, line)
        output.append(self._mapping(indent + offset, mapping))

    def _node_value(
        self, raw_value: str, parent_indent: int, *, allow_indentless: bool = False
    ) -> object:
        anchor = _NODE_ANCHOR.fullmatch(raw_value)
        if anchor is None:
            return self._value(raw_value, parent_indent, allow_indentless)
        value = self._value(anchor.group(2) or "", parent_indent, allow_indentless)
        self._anchors[anchor.group(1)] = value
        return value

    def _value(self, value: str, parent_indent: int, allow_indentless: bool) -> object:  # noqa: PLR0911
        text = _trim_end(value)
        if not text:
            self._skip_ignored()
            following = self._line(self._index)
            if following is None:
                return None
            if following.indent > parent_indent:
                return self._node(following.indent, parent_indent)
            if (
                allow_indentless
                and following.indent == parent_indent
                and _is_sequence_entry(following.text)
            ):
                return self._sequence(parent_indent)
            return None
        if _BLOCK_INDICATOR.fullmatch(text):
            return self._block_scalar(text, parent_indent)
        # Keep escaped trailing whitespace in quoted values.
        if value.startswith(('"', "'")):
            return self._quoted_value(value, parent_indent)
        if text.startswith("*"):
            name = _trim(text[1:])
            if name not in self._anchors:
                raise ValueError(f"Unknown YAML alias '*{name}'")
            return self._anchors[name]
        if text.startswith(("[", "{")):
            # Untrimmed: an escaped space may end a quoted scalar's first line.
            return self._flow_value(value, parent_indent)
        return self._plain_value(text, parent_indent)

    def _flow_value(self, text: str, parent_indent: int) -> object:
        def next_line(depth: int, continuation: _Continuation) -> str | None:
            following = self._line(self._index)
            if following is None:
                return None
            # Continuation lines are more indented than the parent; a closing
            # bracket may sit at its indentation, but not inside a quoted scalar.
            quoted = continuation is _Continuation.QUOTED
            content = len(_trim(following.raw if quoted else following.text)) > 0
            if content and following.indent < parent_indent:
                return None
            if (
                content
                and following.indent == parent_indent
                and (quoted or not _CLOSE_BRACKET.match(following.text))
            ):
                return None
            self._index += 1
            line = following.raw[following.indent :]
            if quoted:
                return line
            # Strip comments again knowing the open collections, so a quoted
            # ``#`` after a comma is kept.
            plain = continuation is _Continuation.PLAIN
            return _strip_comment(line, depth, token_start=not plain)

        return _FlowParser(text, self._anchors, next_line).parse()

    def _plain_value(self, value: str, parent_indent: int) -> object:
        first = self._lines[self._index - 1]
        if _COLON_SPACE.search(value):
            self._fail(first, "Invalid colon in plain scalar")
        output = value
        terminated = _find_indicator(first.raw, "#") != -1
        while not terminated:
            blank_lines = self._skip_blank_lines()
            following = self._line(self._index)
            if following is None or following.indent <= parent_indent:
                break
            self._reject_tab_indent(following)
            # Quotes in plain continuations are literal.
            content = following.raw[following.indent :]
            comment = _CONTINUATION_COMMENT.search(content)
            text = _trim_end(content if comment is None else content[: comment.start()])
            if not text:
                break
            if _COLON_SPACE.search(text):
                self._fail(following, "Invalid colon in plain scalar")
            self._reject_tab_indented_blank_lines(blank_lines, parent_indent)
            output += _fold_line_break(blank_lines) + text
            self._index += 1
            terminated = comment is not None
        return _parse_scalar(output)

    def _quoted_value(self, value: str, parent_indent: int) -> object:
        quote = value[0]
        output = quote
        line = value[1:]
        while True:
            end = _closing_quote(line, quote, 0)
            if end != -1:
                rest = line[end + 1 :]
                if _trim(rest) and not _COMMENT_AFTER_QUOTE.match(rest):
                    raise ValueError("Unexpected content after quoted YAML scalar")
                return _parse_scalar(output + line[: end + 1])
            if quote == '"' and _ends_with_escape(line):
                output += line[:-1]
            else:
                blank_lines = self._skip_blank_lines()
                self._reject_tab_indented_blank_lines(blank_lines, parent_indent)
                output += _trim_folded_end(line, quote) + _fold_line_break(blank_lines)
            following = self._line(self._index)
            self._index += 1
            if following is None:
                raise ValueError("Unterminated quoted YAML scalar")
            self._reject_tab_indent(following)
            if _trim(following.raw) and following.indent <= parent_indent:
                self._fail(following, "Invalid quoted scalar indentation")
            line = _trim_start(following.raw)

    def _block_scalar(self, indicator: str, parent_indent: int) -> str:
        style = indicator[0]
        chomp = "strip" if "-" in indicator else "keep" if "+" in indicator else "clip"
        explicit = re.sub("[^1-9]", "", indicator)
        start = self._index
        end = start
        content_indent = parent_indent + int(explicit) if explicit else None
        has_content = False

        while end < len(self._lines):
            line = self._lines[end]
            # Only spaces make a line empty; a tab after the indentation is content.
            if _NOT_SPACE.search(line.raw):
                if content_indent is None and line.indent > parent_indent:
                    # The first non-empty line sets the indentation, which no
                    # leading empty line may exceed.
                    for empty in self._lines[start:end]:
                        if empty.indent > line.indent:
                            self._fail(
                                empty,
                                "Leading empty lines cannot be more indented than the block"
                                " scalar content",
                            )
                    content_indent = line.indent
                if content_indent is not None and line.indent >= content_indent:
                    has_content = True
                else:
                    self._reject_tab_indent(line)
                    # A less indented line or comment ends the scalar.
                    if line.indent <= parent_indent or not line.text:
                        break
                    self._fail(
                        line, f"Expected block scalar indentation of {content_indent} spaces"
                    )
            end += 1

        # Whitespace past the indentation is content only once the scalar has
        # a content line.
        cut = content_indent or 0
        content = [line.raw[cut:] if has_content else "" for line in self._lines[start:end]]
        self._index = end

        content_end = len(content)
        while content_end > 0 and not content[content_end - 1]:
            content_end -= 1
        trailing_breaks = max(
            0, len(content) - content_end - (1 if end == len(self._lines) else 0)
        ) + (1 if content_end > 0 and start + content_end < len(self._lines) else 0)
        del content[content_end:]

        output = "\n".join(content) if style == "|" else _fold_block(content)
        if chomp == "keep":
            return output + "\n" * trailing_breaks
        return (
            f"{output}\n" if chomp == "clip" and content_end > 0 and trailing_breaks > 0 else output
        )

    def _reject_tab_indent(self, line: _Line) -> None:
        if line.tab_indent:
            self._fail(line, "Tabs cannot be used for YAML indentation")

    def _reject_tab_indented_blank_lines(self, count: int, parent_indent: int) -> None:
        for index in range(self._index - count, self._index):
            line = self._lines[index]
            if line.indent <= parent_indent:
                self._reject_tab_indent(line)

    def _skip_blank_lines(self) -> int:
        start = self._index
        while self._index < len(self._lines) and not _trim(self._lines[self._index].raw):
            self._index += 1
        return self._index - start

    def _skip_ignored(self) -> None:
        while self._index < len(self._lines):
            line = self._lines[self._index]
            if _is_ignored(line):
                self._index += 1
            else:
                self._reject_tab_indent(line)
                return

    def _fail(self, line: _Line, message: str) -> Never:
        _fail(line, message)


def _fail(line: _Line, message: str) -> Never:
    raise ValueError(f"{message} at line {line.number}")


def _is_ignored(line: _Line) -> bool:
    """A blank or comment line, or (as pyfect 0.7 reads them) a directive, anywhere."""
    text = _trim_end(line.text)
    return not text or text.startswith("%")


@dataclass(frozen=True, slots=True)
class _Document:
    lines: list[_Line]
    first: _Line
    """The line the document starts on: its ``---`` or its first content line."""


def _documents(lines: list[_Line]) -> list[_Document]:
    """The documents of a stream (YAML 1.2.2 §9.2): ``---`` at the start of a line starts
    one, ``...`` ends one, and content after an end marker starts a bare one. Content on a
    ``---`` line is the document's first line, at its own column. Between documents, a byte
    order mark may start a line, and directives and comments are skipped."""
    documents: list[_Document] = []
    current: _Document | None = None
    for read in lines:
        line = (
            _make_line(read.raw[1:], read.number - 1)
            if current is None and read.raw.startswith("\ufeff")
            else read
        )
        marker = _DOCUMENT_MARKER.match(line.raw)
        if marker is not None and current is not None:
            # The document's text ends with the line break before the marker.
            current.lines.append(_make_line("", line.number - 1))
        if marker is not None and line.raw.startswith("..."):
            if _strip_comment(_trim(line.raw[3:])):
                _fail(line, "Unexpected content after document end marker")
            current = None
        elif marker is not None:
            current = _Document([], line)
            documents.append(current)
            rest = line.raw[3:]
            content = _trim_start(rest)
            if _strip_comment(content):
                start = _make_line(" " * (len(line.raw) - len(content)) + content, line.number - 1)
                if _is_sequence_entry(start.text) or _mapping_separator(start.text) != -1:
                    _fail(line, "Block collections cannot start on a document start line")
                current.lines.append(start)
        elif current is not None:
            current.lines.append(line)
        elif not _is_ignored(line):
            current = _Document([line], line)
            documents.append(current)
    return documents


def _make_line(raw: str, index: int) -> _Line:
    indentation = len(raw) - len(raw.lstrip(" "))
    return _Line(
        raw,
        _strip_comment(raw[indentation:]),
        indentation,
        index + 1,
        # Rejected where the line is read as structure; block scalar content
        # may hold tabs.
        raw[indentation : indentation + 1] == "\t",
    )


def _stream(text: str) -> list[_Document]:
    source = re.sub(r"\r\n?", "\n", text.removeprefix("\ufeff"))
    return _documents([_make_line(raw, i) for i, raw in enumerate(source.split("\n"))])


def parse(text: str) -> object:
    """One YAML document as Python values: mappings are ``dict[str, ...]``,
    sequences ``list``, scalars ``None``, ``bool``, ``int``, ``float`` or
    ``str``; empty or comment-only text is ``None``. Raises ``ValueError`` for
    malformed or unsupported text, for more than one document (``parse_all``
    reads a stream), and for text nested past Python's recursion limit
    (Effect's throws ``RangeError`` past JavaScript's stack)."""
    documents = _stream(text)
    if len(documents) > 1:
        _fail(
            documents[1].first,
            "Expected a single YAML document, use parse_all to parse a document stream",
        )
    return parse_nested(_Parser(documents[0].lines).parse) if documents else None


def parse_all(text: str, /) -> Result[list[object], EncodingError]:
    """Each document of a YAML stream, read as ``parse`` reads one, or an
    ``EncodingError`` for the first that cannot be read. Documents are
    separated by ``---`` and ``...`` at the start of a line; an empty document
    is ``None``, and text holding none is ``[]``. Anchors are scoped to their
    document.

    Unlike ``parse``, which raises ``ValueError`` until pyfect 0.8.0, this
    returns a ``Result``, as Effect's ``parse`` and ``parseAll`` do."""
    try:
        return Ok(
            parse_nested(lambda: [_Parser(document.lines).parse() for document in _stream(text)])
        )
    except ValueError as error:
        return Err(EncodingError(kind="Decode", module="Yaml", input=text, message=str(error)))


def _printed(value: object, print: Callable[[], str]) -> Result[str, EncodingError]:
    try:
        return Ok(print())
    except _yaml_print.PrintError as error:
        return Err(EncodingError(kind="Encode", module="Yaml", input=value, message=str(error)))


def stringify(value: object, /, *, indent: int = 2) -> Result[str, EncodingError]:
    """``value`` as one YAML document, or an ``EncodingError`` naming the path
    of what cannot be printed.

    ``None``, booleans, numbers, strings, lists, tuples and dicts with string
    keys print, collections in block style with keys in insertion order (empty
    ones as ``{}`` and ``[]``), each nested ``indent`` spaces. A string prints
    plain when ``parse`` reads it back unchanged, double-quoted otherwise, so
    ``"true"``, ``"1"``, ``"a: b"`` and the merge key ``"<<"`` stay strings; a
    fixed list of spellings YAML 1.1 parsers read as other types (any case of
    ``yes``, ``no``, ``on``, ``off``, ``y``, ``n``, numbers such as ``1_000``,
    dates such as ``2024-01-01``) and strings starting with ``---`` or ``...``
    are quoted too. Non-printable characters are escaped. A multiline string
    whose lines have no surrounding whitespace prints as a literal block
    scalar. Floats print as floats (``1.0``, not Effect's ``1``), so they
    read back as ``float``; non-finite ones as ``.inf``, ``-.inf`` and ``.nan``.

    A value whose class has ``to_json`` prints as what it gives, as
    ``JSON.stringify``'s ``toJSON``. Any other value, a cycle, nesting past
    1000 collections (counting empty ones, as ``parse`` does) and a key longer
    than 1024 characters once printed fail. Shared values print in full,
    without anchors. The output ends with a line break."""
    return _printed(
        value,
        lambda: _yaml_print.print_document(value, "value", _yaml_print.indent_step(indent)),
    )


def stringify_all(values: Iterable[object], /, *, indent: int = 2) -> Result[str, EncodingError]:
    """``values`` as a stream of YAML documents separated by ``---``, each
    printed as ``stringify`` prints it; an empty iterable is ``""``. A failure
    names its path from the document's index, such as ``value[1].id``."""
    return _printed(
        values, lambda: _yaml_print.print_stream(values, _yaml_print.indent_step(indent))
    )


__all__ = ["MAX_INTEGER_DIGITS", "parse", "parse_all", "stringify", "stringify_all"]
