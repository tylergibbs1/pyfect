"""YAML flow collections (``[a, b]`` and ``{a: 1}``), which may span lines."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import Enum
from typing import Final, Never, Protocol

from pyfect._stack import with_fresh_stack
from pyfect.encoding._yaml_mapping import MappingBuilder, MergeBudget
from pyfect.encoding._yaml_scalar import (
    DEPTH_ERROR,
    MAX_DEPTH,
    parse_scalar,
    read_tag,
    resolve_tag,
)
from pyfect.encoding._yaml_text import (
    BLANKS,
    EXPLICIT_KEY_ERROR,
    KEY_PROPERTY_ERROR,
    SEPARATION,
    closing_quote,
    ends_token,
    ends_with_escape,
    find_indicators,
    fold_flow_lines,
    fold_quoted,
    is_explicit_key,
    plain_start_error,
)

_SEPARATION_RUN = re.compile("[ \t\n]*")
_NAME_END = re.compile(r"[ \t\n,\[\]{}]")
"""Ends an anchor or a tag."""
_ALIAS_END = re.compile(r"[ \t\n,\]}]")
"""Ends an alias; a tag must be followed by one of these too."""
_VERBATIM_TAG_END = re.compile(">")
_PLAIN_END = re.compile(r"[,\]}]|:(?=[ \t,\[\]{}]|\Z)")
"""Ends a plain scalar, or separates it, a key, from its value (YAML 1.2.2 §7.3.3)."""
_OPEN_BRACKET = re.compile(r"[\[{]")
_ENTRY_END: Final = (",", "]", "}")


class NextLine(Protocol):
    def __call__(self, *, quoted: bool) -> str | None:
        """The next line of the collection without its indentation, its comment kept, or
        ``None`` when the collection cannot continue there. ``quoted`` asks for one that
        continues a quoted scalar."""
        ...


class _Continuation(Enum):
    """What the next line continues, which decides how its comment is found."""

    TOKEN = "token"
    PLAIN = "plain"
    """A plain scalar, whose quotes are text."""
    QUOTED = "quoted"
    """A quoted scalar, whose ``#`` is text."""


class FlowParser:
    def __init__(
        self,
        text: str,
        anchors: dict[str, object],
        merges: MergeBudget,
        next_line: NextLine,
        *,
        block_depth: int,
        commented: bool,
    ) -> None:
        # Only the line being read is held, after a line break when it continues the
        # collection: joining the lines would copy them all once per line.
        self._line = text
        self._offset = 0
        """The length of the lines before, for error offsets."""
        self._anchors = anchors
        self._merges = merges
        self._next_line = next_line
        self._index = 0
        self._depth = block_depth
        self._block_depth = block_depth
        self._commented = commented
        """Whether a comment ended the line: no plain scalar continues after one (YAML 1.2.2
        §6.6)."""
        self._after_json_node = False
        """Whether a quoted scalar or a collection was just read: the ``:`` after it, maybe on
        a later line, needs no white space."""
        self._plain_text: str | None = None
        """The source of the last plain scalar, which a scalar tag reads."""

    @property
    def held(self) -> int:
        """Characters of input held: the line being read."""
        return len(self._line)

    def parse(self) -> object:
        value = self._value()
        self._skip_separation()
        if self._index != len(self._line):
            self._fail("Unexpected flow collection content")
        return value

    def _value(self) -> object:  # noqa: PLR0911 - one return per kind of node
        self._skip_separation()
        match self._peek():
            case "[":
                return self._nested(self._sequence)
            case "{":
                return self._nested(self._mapping)
            case ('"' | "'") as quote:
                return parse_scalar(self._read_quoted(quote))
            case "*":
                return self._alias()
            case "&":
                return self._anchored()
            case "!":
                return self._tagged(anchored=False)
            case _:
                self._plain_text = self._read_plain()
                return parse_scalar(self._plain_text)

    def _nested[A](self, read: Callable[[], A]) -> A:
        self._depth += 1
        if self._depth > MAX_DEPTH:
            self._fail(DEPTH_ERROR)
        value = with_fresh_stack(read)
        self._depth -= 1
        return value

    def _alias(self) -> object:
        self._index += 1
        name = self._read_until(_ALIAS_END)
        if name not in self._anchors:
            self._fail(f"Unknown alias '*{name}'")
        return self._anchors[name]

    def _anchored(self) -> object:
        self._index += 1
        name = self._read_until(_NAME_END)
        if name == "" or self._peek() in ("[", "{"):
            self._fail("Invalid anchor")
        self._skip_separation()
        following = self._peek()
        if following == "&":
            self._fail("Multiple anchors on one node")
        if following == "*":
            self._fail("An alias cannot have an anchor")
        value = self._tagged(anchored=True) if following == "!" else self._value()
        self._anchors[name] = value
        return value

    def _tagged(self, *, anchored: bool) -> object:
        """A tag, then an anchor unless one came before the tag, then their node."""
        tag = self._read_tag()
        self._skip_separation()
        anchor: str | None = None
        if self._peek() == "&" and not anchored:
            self._index += 1
            anchor = self._read_until(_NAME_END)
            if anchor == "":
                self._fail("Invalid anchor")
            self._skip_separation()
        match self._peek():
            case "&":
                self._fail("Multiple anchors on one node")
            case "!":
                self._fail("Multiple tags on one node")
            case "*":
                self._fail("An alias cannot have a tag")
            case _:
                pass
        self._plain_text = None
        node = self._value()
        value = resolve_tag(tag, node, self._plain_text, self._fail)
        if anchor is not None:
            self._anchors[anchor] = value
        return value

    def _entries(self, open: str, close: str, read_entry: Callable[[], None]) -> None:
        """The entries of a collection; its last may be followed by a comma."""
        self._expect(open)
        if self._closes(close):
            return
        while True:
            read_entry()
            if self._closes(close):
                return
            self._expect(",")
            if self._closes(close):
                return

    def _closes(self, bracket: str) -> bool:
        self._skip_separation()
        if self._peek() != bracket:
            return False
        self._index += 1
        self._after_json_node = True
        return True

    def _sequence(self) -> list[object]:
        output: list[object] = []
        self._entries("[", "]", lambda: output.append(self._sequence_entry()))
        return output

    def _sequence_entry(self) -> object:
        """A value, or a single ``key: value`` pair read as a one-entry mapping, whose key is on
        one line (YAML 1.2.2 §7.4.1)."""
        if self._peek() == ",":
            self._fail("Flow sequence entries cannot be empty")
        start, offset = self._index, self._offset
        is_collection = self._peek() in ("[", "{")
        value = self._value()
        self._skip_separation()
        if self._peek() != ":":
            return value
        if is_collection:
            self._fail("A flow collection cannot be a mapping key")
        if self._offset != offset:
            self._fail("A flow sequence pair must start on the line of its key")
        # Read again as a key, which converts differently from a value.
        self._index = start
        return self._nested(self._pair)

    def _pair(self) -> dict[str, object]:
        mapping = MappingBuilder(self._merges)
        self._mapping_entry(mapping)
        return mapping.output

    def _mapping(self) -> dict[str, object]:
        mapping = MappingBuilder(self._merges)
        self._entries("{", "}", lambda: self._mapping_entry(mapping))
        return mapping.output

    def _mapping_entry(self, mapping: MappingBuilder) -> None:
        """A key and its value, which is empty when ``,`` or the end of the collection follows
        the key (YAML 1.2.2 §7.4)."""
        key = self._read_key()
        self._skip_separation()
        value = None
        if self._peek() not in _ENTRY_END:
            self._expect(":")
            value = self._value()
        mapping.add(key, value, self._fail)

    def _read_key(self) -> str:
        """A key's source text."""
        self._skip_separation()
        character = self._peek()
        if character in ("&", "!", "*"):
            self._fail(KEY_PROPERTY_ERROR)
        if character in ('"', "'"):
            return self._read_quoted(character)
        text = self._read_plain()
        # A comment or a line break may separate the key from its ``:``.
        self._skip_separation()
        if self._peek() != ":":
            if text == "":
                self._expect(":")
            # ``{a:1}`` could be a key without a value or a JSON-like pair.
            if ":" in text:
                self._fail(
                    f"Flow mapping key '{text}' has no value, add a space after ':' or quote the"
                    " key"
                )
        return text

    def _read_plain(self) -> str:
        # Read from the source: folding hides the white space after a ``-``, and the ``:``
        # after a ``?`` is no part of the text (YAML 1.2.2 §7.3.3).
        if self._peek() == "-" and ends_token(self._line, self._index + 1):
            self._fail(
                "A flow plain scalar cannot start with '-' followed by white space or a flow"
                " indicator"
            )
        start = self._offset + self._index
        source = self._read_until(_PLAIN_END, _Continuation.PLAIN)
        text = fold_flow_lines(source).strip(SEPARATION)
        if (error := plain_start_error(text)) is not None:
            self._fail(error, start)
        if is_explicit_key(text) and not (source == "?" and self._peek() == ":"):
            self._fail(EXPLICIT_KEY_ERROR)
        if _OPEN_BRACKET.search(text):
            self._fail("A flow plain scalar cannot contain '[' or '{'", start)
        return text

    def _read_quoted(self, quote: str) -> str:
        """A quoted scalar's source, its line breaks folded (YAML 1.2.2 §7.3)."""
        scalar_start = self._offset + self._index
        pieces: list[str] = []
        start = self._index
        content_start = start + 1
        while (end := closing_quote(self._line, quote, content_start)) == -1:
            pieces.append(self._line[start:])
            # An escape at the end of the line takes the line break.
            content_start = 1 if quote == '"' and ends_with_escape(self._line) else 0
            if not self._next_chunk(_Continuation.QUOTED):
                self._fail("Unterminated quoted scalar", scalar_start)
            start = 0
        self._index = end + 1
        pieces.append(self._line[start : self._index])
        self._after_json_node = True
        if len(pieces) == 1:
            return pieces[0]
        # The closing line was read with its comment, which is found from its closing quote.
        rest = self._line[self._index :]
        if not rest.startswith("#"):
            self._line = self._line[: self._index] + self._without_comment(
                rest, _Continuation.TOKEN
            )
        return fold_quoted("".join(pieces).split("\n"))

    def _read_tag(self) -> str:
        """A tag, which its node, a flow indicator or the end of the line must follow (YAML
        1.2.2 §7.5)."""
        if self._line.startswith("<", self._index + 1):
            source = self._read_until(_VERBATIM_TAG_END)
            if self._peek() == ">":
                self._index += 1
                source += ">"
        else:
            source = self._read_until(_NAME_END)
        tag = read_tag(source, self._fail)
        if self._index < len(self._line) and not _ALIAS_END.match(self._line, self._index):
            self._fail(f"Expected white space after the YAML tag {tag}")
        return tag

    def _read_until(
        self, stop: re.Pattern[str], continuation: _Continuation = _Continuation.TOKEN
    ) -> str:
        """The source up to ``stop``, over line breaks; a plain scalar also stops at the end of
        a line that a comment ended."""
        self._after_json_node = False
        is_plain = continuation is _Continuation.PLAIN
        pieces: list[str] = []
        start = self._index
        while (found := stop.search(self._line, self._index)) is None:
            pieces.append(self._line[start:])
            self._index = len(self._line)
            if (is_plain and self._commented) or not self._next_chunk(continuation):
                return "".join(pieces)
            start = self._index
        self._index = found.start()
        pieces.append(self._line[start : self._index])
        return "".join(pieces)

    def _next_chunk(self, continuation: _Continuation) -> bool:
        """Moves to the collection's next line; ``False`` when it is closed or has none."""
        if self._depth == self._block_depth:
            return False
        line = self._next_line(quoted=continuation is _Continuation.QUOTED)
        if line is None:
            return False
        self._commented = False
        if continuation is not _Continuation.QUOTED:
            line = self._without_comment(line, continuation)
        self._offset += len(self._line)
        self._line = f"\n{line}"
        self._index = 0
        return True

    def _without_comment(self, text: str, continuation: _Continuation) -> str:
        is_plain = continuation is _Continuation.PLAIN
        comment = find_indicators(
            text,
            self._depth - self._block_depth,
            token_start=not is_plain,
            after_json_node=not is_plain and self._after_json_node,
        ).comment
        if comment == -1:
            return text
        self._commented = True
        return text[:comment].rstrip(BLANKS)

    def _skip_separation(self) -> None:
        while True:
            found = _SEPARATION_RUN.match(self._line, self._index)
            self._index = self._index if found is None else found.end()
            if self._index < len(self._line) or not self._next_chunk(_Continuation.TOKEN):
                return

    def _expect(self, character: str) -> None:
        if self._peek() != character:
            self._fail(f"Expected '{character}'")
        self._index += 1
        self._after_json_node = False

    def _peek(self) -> str:
        if self._index == len(self._line):
            self._next_chunk(_Continuation.TOKEN)
        return self._line[self._index : self._index + 1]

    def _fail(self, message: str, offset: int | None = None) -> Never:
        place = self._offset + self._index if offset is None else offset
        raise ValueError(f"{message} at flow offset {place}")
