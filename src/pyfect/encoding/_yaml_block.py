"""YAML streams, documents, block collections and scalars (Effect's ``YamlParser``)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final, Never

from pyfect._stack import with_fresh_stack
from pyfect.encoding._yaml_flow import FlowParser
from pyfect.encoding._yaml_mapping import MappingBuilder, MergeBudget
from pyfect.encoding._yaml_scalar import (
    DEPTH_ERROR,
    MAX_DEPTH,
    Fail,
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
    ends_with_escape,
    find_indicators,
    fold_block,
    fold_line_break,
    is_blank,
    is_explicit_key,
    is_sequence_entry,
    plain_start_error,
    skip_blanks,
    strip_comment,
    trim_folded_end,
)

_DOCUMENT_MARKER = re.compile(r"(?:---|\.\.\.)(?:[ \t]|\Z)")
_BOM: Final = "\ufeff"
_NODE_ANCHOR = re.compile(r"&([^ \t,\[\]{}]++)(?:[ \t]++|\Z)")
_NAMED_ANCHOR = re.compile(r"&[^ \t,\[\]{}]")
_BLOCK_SCALAR_HEADER = re.compile(r"[|>](?:[1-9]?[+-]?|[+-]?[1-9]?)")
_COLON_IN_PLAIN = re.compile(r":(?:[ \t]|\Z)")
_COMMENT_IN_PLAIN = re.compile(r"(?:^|[ \t])#")
_COMMENT_AFTER_QUOTE = re.compile(r"[ \t]+#")
_TAB_INDENT_ERROR: Final = "Tabs cannot be used for YAML indentation"


@dataclass(frozen=True, slots=True)
class _Line:
    raw: str
    text: str
    """Without its indentation and its comment."""
    indent: int
    number: int
    tab_indent: bool
    """Whether a tab follows the indentation, which is refused where the line is read as
    structure: a block scalar's content may hold one."""
    commented: bool
    """Whether a comment outside flow collections ends it."""
    separator: int
    """Where in ``text`` the ``:`` after a mapping key is, or -1."""

    @property
    def is_marker(self) -> bool:
        return _DOCUMENT_MARKER.match(self.raw) is not None

    @property
    def is_document_start(self) -> bool:
        return self.is_marker and self.raw.startswith("---")

    @property
    def is_directive(self) -> bool:
        return self.raw.startswith("%")


def _make_line(raw: str, number: int) -> _Line:
    indent = len(raw) - len(raw.lstrip(" "))
    comment, separator = find_indicators(raw)
    return _Line(
        raw=raw,
        text=raw[indent:] if comment == -1 else raw[indent:comment].rstrip(BLANKS),
        indent=indent,
        number=number,
        tab_indent=raw.startswith("\t", indent),
        commented=comment != -1,
        separator=separator if separator == -1 else separator - indent,
    )


@dataclass(frozen=True, slots=True)
class _Entry:
    """An entry of a block collection, at ``start`` in the text of its line: after the dash of
    the sequence it is in when it starts a compact collection (``- - a``, ``- a: 1``)."""

    line: _Line
    start: int = 0


@dataclass(frozen=True, slots=True)
class _Properties:
    anchor: str | None = None
    tag: str | None = None

    def merge(self, inner: _Properties) -> _Properties:
        """These, from an earlier line, and ``inner``, which belong to the same node."""
        if self.anchor is not None and inner.anchor is not None:
            _raise("Multiple anchors on one node")
        if self.tag is not None and inner.tag is not None:
            _raise("Multiple tags on one node")
        return _Properties(
            inner.anchor if self.anchor is None else self.anchor,
            inner.tag if self.tag is None else self.tag,
        )


_NO_PROPERTIES: Final = _Properties()


def _read_properties(text: str) -> tuple[_Properties, str]:
    """The node properties at the start of ``text``, an anchor and a tag in either order, and
    the rest of it."""
    anchor: str | None = None
    tag: str | None = None
    while text.startswith(("&", "!")):
        if anchor is None and (found := _NODE_ANCHOR.match(text)) is not None:
            anchor = found[1]
            text = text[found.end() :]
        elif text.startswith("!"):
            if tag is not None:
                _raise("Multiple tags on one node")
            tag = read_tag(text, _raise)
            text = text[len(tag) :]
            if text and text[0] not in BLANKS:
                _raise(f"Expected white space after the YAML tag {tag}")
            text = text.lstrip(BLANKS)
        elif anchor is not None and _NAMED_ANCHOR.match(text):
            _raise("Multiple anchors on one node")
        else:
            _raise("Invalid anchor")
    return _Properties(anchor, tag), text


def _raise(message: str) -> Never:
    raise ValueError(message)


def _fail_at(line: _Line) -> Fail:
    def fail(message: str) -> Never:
        raise ValueError(f"{message} at line {line.number}")

    return fail


def _reject_tab_indent(line: _Line) -> None:
    if line.tab_indent:
        _fail_at(line)(_TAB_INDENT_ERROR)


class YamlParser:
    def __init__(self, text: str) -> None:
        raws = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self._lines = [_make_line(raw, number) for number, raw in enumerate(raws, 1)]
        self._index = 0
        # Lines from here on belong to the next document.
        self._document_end = len(self._lines)
        # Anchors and the merge budget are scoped to one document.
        self._anchors: dict[str, object] = {}
        self._merges = MergeBudget()
        self._depth = 0
        self._plain_text: str | None = None
        """The source of the last plain scalar, which a scalar tag reads."""

    def _line(self) -> _Line | None:
        """The next line of the document."""
        return self._lines[self._index] if self._index < self._document_end else None

    # ------------------------------------------------------------- documents

    def parse_one(self) -> object:
        """The only document, or ``None`` without any."""
        documents = self._stream(1)
        return documents[0] if documents else None

    def parse_all(self) -> list[object]:
        return self._stream(None)

    def _stream(self, limit: int | None) -> list[object]:
        """The documents of the stream (YAML 1.2.2 §9.2); more than ``limit`` are refused."""
        documents: list[object] = []
        # Whether a document prefix may be here: at the start and after a ``...``.
        in_prefix = True
        while True:
            self._skip_ignored()
            line = self._line()
            if line is None:
                return documents
            fail = _fail_at(line)
            if in_prefix and line.raw.startswith(_BOM):
                self._lines[self._index] = _make_line(line.raw.lstrip(_BOM), line.number)
                continue
            if line.is_marker and not line.is_document_start:
                if strip_comment(line.raw) != "...":
                    fail("Unexpected content after document end marker")
                self._index += 1
                in_prefix = True
                continue
            if not in_prefix and not line.is_document_start:
                fail("Unexpected content")
            if limit is not None and len(documents) >= limit:
                fail("Expected a single YAML document, use parse_all to parse a document stream")
            if in_prefix:
                self._directives()
            documents.append(self._document())
            in_prefix = False

    def _directives(self) -> None:
        """Directives, of which only ``%YAML 1.2`` is supported, and which a ``---`` must
        follow (YAML 1.2.2 §6.8)."""
        has_version = False
        while (line := self._line()) is not None and line.is_directive:
            fail = _fail_at(line)
            name, *parameters = re.split("[ \t]+", strip_comment(line.raw[1:]))
            if name != "YAML":
                fail(f"Unsupported YAML directive '%{name}'")
            if has_version:
                fail("Duplicate %YAML directive")
            if parameters != ["1.2"]:
                fail(f"Unsupported YAML version '{' '.join(parameters)}', only 1.2 is supported")
            has_version = True
            self._index += 1
            self._skip_ignored()
        if has_version and (line is None or not line.is_document_start):
            _fail_at(line or self._lines[self._index - 1])("Expected '---' after YAML directives")

    def _document(self) -> object:
        start = self._lines[self._index]
        if start.is_document_start:
            self._index += 1
        end = self._index
        while end < len(self._lines) and not self._lines[end].is_marker:
            end += 1
        self._document_end = end
        self._anchors = {}
        self._merges = MergeBudget()
        value = self._document_content(start)
        self._document_end = len(self._lines)
        return value

    def _document_content(self, start: _Line) -> object:
        if start.is_document_start:
            # The marker hid quotes and flow openers from the scan of the whole line.
            source = start.raw[3:].lstrip(BLANKS)
            comment, separator = find_indicators(source)
            content = source if comment == -1 else source[:comment].rstrip(BLANKS)
            if content:
                self._lines[self._index - 1] = replace(start, commented=comment != -1)
                if is_sequence_entry(content) or separator != -1:
                    _fail_at(start)("Block collections cannot start on the document start line")
                return self._node_value(content, -1)
        self._skip_ignored()
        line = self._line()
        return None if line is None else self._node(line.indent, line.indent - 1)

    # ------------------------------------------------------ block collections

    def _nested[A](self, read: Callable[[], A]) -> A:
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise ValueError(DEPTH_ERROR)
        value = with_fresh_stack(read)
        self._depth -= 1
        return value

    def _node(self, indent: int, parent_indent: int, *, allow_indentless: bool = False) -> object:
        """The node on the next line. ``allow_indentless`` is for a mapping value, whose block
        sequence may sit at the mapping's indentation (YAML 1.2.2 §8.2.1)."""
        self._skip_ignored()
        line = self._line()
        if line is None:
            return None
        if line.indent != indent:
            _fail_at(line)(f"Expected indentation of {indent} spaces")
        if is_explicit_key(line.text):
            _fail_at(line)(EXPLICIT_KEY_ERROR)
        if is_sequence_entry(line.text):
            return self._nested(lambda: self._sequence(indent))
        if line.separator != -1:
            return self._nested(lambda: self._mapping(indent))
        self._index += 1
        return self._node_value(line.text, parent_indent, allow_indentless=allow_indentless)

    def _next_entry(self, indent: int) -> _Entry | None:
        """The next line, when it is in the block collection at ``indent``."""
        self._skip_ignored()
        line = self._line()
        if line is None or line.indent < indent:
            return None
        if line.indent > indent:
            _fail_at(line)(f"Unexpected indentation of {line.indent} spaces")
        return _Entry(line)

    def _mapping(self, indent: int, first: _Entry | None = None) -> dict[str, object]:
        mapping = MappingBuilder(self._merges)
        if first is not None:
            self._mapping_entry(mapping, first, indent)
        while (entry := self._next_entry(indent)) is not None:
            if is_explicit_key(entry.line.text):
                _fail_at(entry.line)(EXPLICIT_KEY_ERROR)
            if entry.line.separator == -1:
                break
            self._index += 1
            self._mapping_entry(mapping, entry, indent)
        return mapping.output

    def _mapping_entry(self, mapping: MappingBuilder, entry: _Entry, indent: int) -> None:
        text, separator = entry.line.text, entry.line.separator
        fail = _fail_at(entry.line)
        key = _block_key(text[entry.start : separator], fail)
        value = self._node_value(
            text[skip_blanks(text, separator + 1) :], indent, allow_indentless=True
        )
        mapping.add(key, value, fail)

    def _sequence(self, indent: int, first: _Entry | None = None) -> list[object]:
        output: list[object] = []
        if first is not None:
            output.append(self._sequence_entry(first, indent))
        while (entry := self._next_entry(indent)) is not None:
            if not is_sequence_entry(entry.line.text):
                break
            self._index += 1
            output.append(self._sequence_entry(entry, indent))
        return output

    def _sequence_entry(self, entry: _Entry, indent: int) -> object:
        """The value after a dash. A compact collection is indented to its first character,
        which may sit more than one space after the dash."""
        line = entry.line
        text = line.text
        start = skip_blanks(text, entry.start + 1)
        if is_explicit_key(text, start):
            _fail_at(line)(EXPLICIT_KEY_ERROR)
        is_sequence = is_sequence_entry(text, start)
        if not is_sequence and line.separator == -1:
            return self._node_value(text[start:], indent)
        if text.find("\t", entry.start, start) != -1:
            _fail_at(line)(_TAB_INDENT_ERROR)
        column = indent + start - entry.start
        first = _Entry(line, start)
        if is_sequence:
            return self._nested(lambda: self._sequence(column, first))
        return self._nested(lambda: self._mapping(column, first))

    # ----------------------------------------------------------------- nodes

    def _node_value(
        self,
        source: str,
        parent_indent: int,
        *,
        allow_indentless: bool = False,
        outer: _Properties = _NO_PROPERTIES,
    ) -> object:
        """The node that starts with ``source``, the rest of the line just read; ``outer`` are
        its properties from an earlier line."""
        own, rest = _read_properties(source)
        properties = outer.merge(own)
        if properties == _NO_PROPERTIES:
            return self._value(rest, parent_indent, allow_indentless)
        tag = properties.tag
        if rest.startswith("*"):
            _raise(f"An alias cannot have {'an anchor' if tag is None else 'a tag'}")
        if is_blank(rest) and (following := self._scalar_line(parent_indent)) is not None:
            self._index += 1
            return self._node_value(
                following.text,
                parent_indent,
                allow_indentless=allow_indentless,
                outer=properties,
            )
        self._plain_text = None
        value = self._value(rest, parent_indent, allow_indentless)
        if tag is not None:
            value = resolve_tag(tag, value, self._plain_text, _raise)
        if properties.anchor is not None:
            self._anchors[properties.anchor] = value
        return value

    def _scalar_line(self, parent_indent: int) -> _Line | None:
        """The next line, when a node whose properties end a line goes on there without
        starting a block collection (YAML 1.2.2 §6.9)."""
        self._skip_ignored()
        line = self._line()
        if line is None or line.indent <= parent_indent or line.separator != -1:
            return None
        if is_explicit_key(line.text) or is_sequence_entry(line.text):
            return None
        return line

    def _value(self, source: str, parent_indent: int, allow_indentless: bool) -> object:
        text = source.rstrip(BLANKS)
        if not text:
            return self._block_value(parent_indent, allow_indentless)
        if is_explicit_key(text):
            _raise(EXPLICIT_KEY_ERROR)
        if is_sequence_entry(text):
            _raise("A block sequence cannot start on the same line as a mapping key or anchor")
        if _BLOCK_SCALAR_HEADER.fullmatch(text):
            return self._block_scalar(text, parent_indent)
        # These two are read with the blanks at their end, the last of which may be escaped.
        if text[0] in "\"'":
            return self._quoted_value(source, parent_indent)
        if text[0] in "[{":
            return self._flow_value(source, parent_indent)
        if text[0] == "*":
            name = text[1:].strip(SEPARATION)
            if name not in self._anchors:
                _raise(f"Unknown YAML alias '*{name}'")
            return self._anchors[name]
        return self._plain_value(text, parent_indent)

    def _block_value(self, parent_indent: int, allow_indentless: bool) -> object:
        """The node on the lines after a value that is empty on its own line."""
        self._skip_ignored()
        line = self._line()
        if line is None:
            return None
        if line.indent > parent_indent:
            return self._node(line.indent, parent_indent, allow_indentless=allow_indentless)
        if allow_indentless and line.indent == parent_indent and is_sequence_entry(line.text):
            return self._nested(lambda: self._sequence(parent_indent))
        return None

    def _flow_value(self, source: str, parent_indent: int) -> object:
        def next_line(*, quoted: bool) -> str | None:
            line = self._line()
            if line is None:
                return None
            if not is_blank(line.raw if quoted else line.text) and line.indent <= parent_indent:
                # A closing bracket may sit at the parent's indentation.
                closes = not quoted and line.text.startswith(("]", "}"))
                if line.indent < parent_indent or not closes:
                    return None
            self._index += 1
            return line.raw[line.indent :]

        return FlowParser(
            source,
            self._anchors,
            self._merges,
            next_line,
            block_depth=self._depth,
            commented=self._lines[self._index - 1].commented,
        ).parse()

    # --------------------------------------------------------------- scalars

    def _plain_value(self, text: str, parent_indent: int) -> object:
        first = self._lines[self._index - 1]
        if text[0] in "|>":
            _fail_at(first)(f"Invalid block scalar header, quote text that starts with '{text[0]}'")
        if (error := plain_start_error(text)) is not None:
            _fail_at(first)(error)
        if _COLON_IN_PLAIN.search(text):
            _fail_at(first)("Invalid colon in plain scalar")
        output = [text]
        commented = first.commented
        while not commented:
            blank_lines = self._skip_blank_lines()
            line = self._line()
            if line is None or line.indent <= parent_indent:
                break
            _reject_tab_indent(line)
            # Quotes in a continuation are text.
            content = line.raw[line.indent :]
            comment = _COMMENT_IN_PLAIN.search(content)
            commented = comment is not None
            body = (content if comment is None else content[: comment.start()]).rstrip(BLANKS)
            if not body:
                break
            if _COLON_IN_PLAIN.search(body):
                _fail_at(line)("Invalid colon in plain scalar")
            self._reject_tab_indented_blank_lines(blank_lines, parent_indent)
            output += (fold_line_break(blank_lines), body)
            self._index += 1
        self._plain_text = "".join(output)
        return parse_scalar(self._plain_text)

    def _quoted_value(self, source: str, parent_indent: int) -> object:
        quote = source[0]
        output = [quote]
        content = source[1:]
        while (end := closing_quote(content, quote, 0)) == -1:
            if quote == '"' and ends_with_escape(content):
                output.append(content[:-1])
            else:
                blank_lines = self._skip_blank_lines()
                self._reject_tab_indented_blank_lines(blank_lines, parent_indent)
                output += (trim_folded_end(content, quote), fold_line_break(blank_lines))
            line = self._line()
            if line is None:
                _raise("Unterminated quoted YAML scalar")
            self._index += 1
            _reject_tab_indent(line)
            if not is_blank(line.raw) and line.indent <= parent_indent:
                _fail_at(line)("Invalid quoted scalar indentation")
            content = line.raw.lstrip(BLANKS)
        rest = content[end + 1 :]
        if not is_blank(rest) and not _COMMENT_AFTER_QUOTE.match(rest):
            _raise("Unexpected content after quoted YAML scalar")
        output.append(content[: end + 1])
        return parse_scalar("".join(output))

    def _block_scalar(self, header: str, parent_indent: int) -> str:
        start = self._index
        explicit = header.strip("|>+-")
        indent = self._block_scalar_lines(
            parent_indent, parent_indent + int(explicit) if explicit else None
        )
        # White space past the indentation is content only with a line that has content.
        content = [
            "" if indent is None else line.raw[indent:] for line in self._lines[start : self._index]
        ]
        content_end = len(content)
        while content_end > 0 and not content[content_end - 1]:
            content_end -= 1
        at_end = self._index == len(self._lines)
        breaks = max(0, len(content) - content_end - at_end)
        if content_end > 0 and start + content_end < len(self._lines):
            breaks += 1
        del content[content_end:]
        output = "\n".join(content) if header[0] == "|" else fold_block(content)
        if "+" in header:
            return output + "\n" * breaks
        return f"{output}\n" if "-" not in header and content_end > 0 and breaks > 0 else output

    def _block_scalar_lines(self, parent_indent: int, indent: int | None) -> int | None:
        """Reads the lines of a block scalar. Returns its content's indentation, which its
        header gives (``indent``) or its first line with content sets, or ``None`` without
        content."""
        start = self._index
        has_content = False
        while (line := self._line()) is not None:
            # Only spaces make a line empty; a tab after the indentation is content.
            if line.raw.strip(" "):
                if indent is None and line.indent > parent_indent:
                    for empty in self._lines[start : self._index]:
                        if empty.indent > line.indent:
                            _fail_at(empty)(
                                "Leading empty lines cannot be more indented than the block"
                                " scalar content"
                            )
                    indent = line.indent
                if indent is not None and line.indent >= indent:
                    has_content = True
                else:
                    _reject_tab_indent(line)
                    # A less indented line or a comment ends the scalar.
                    if line.indent <= parent_indent or not line.text:
                        break
                    _fail_at(line)(f"Expected block scalar indentation of {indent} spaces")
            self._index += 1
        return indent if has_content else None

    # ----------------------------------------------------------------- lines

    def _reject_tab_indented_blank_lines(self, count: int, parent_indent: int) -> None:
        for line in self._lines[self._index - count : self._index]:
            if line.indent <= parent_indent:
                _reject_tab_indent(line)

    def _skip_blank_lines(self) -> int:
        start = self._index
        while (line := self._line()) is not None and is_blank(line.raw):
            self._index += 1
        return self._index - start

    def _skip_ignored(self) -> None:
        while (line := self._line()) is not None:
            if not is_blank(line.text):
                _reject_tab_indent(line)
                return
            self._index += 1


def _block_key(source: str, fail: Fail) -> str:
    """A key's source text, from what is before its ``:``."""
    text = source.strip(SEPARATION)
    if text.startswith(("&", "!", "*")):
        fail(KEY_PROPERTY_ERROR)
    if (error := plain_start_error(text)) is not None:
        fail(error)
    # ``?`` directly before the ``:`` is a plain key (YAML 1.2.2 §7.3.3).
    if is_explicit_key(text) and not (text == "?" and source.endswith("?")):
        fail(EXPLICIT_KEY_ERROR)
    quote = text[:1]
    if quote in ('"', "'") and closing_quote(text, quote, 1) != len(text) - 1:
        fail("Unexpected content after quoted YAML key")
    return text
