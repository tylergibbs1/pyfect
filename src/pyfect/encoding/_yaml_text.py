"""The text level of YAML: white space, indicators, comments and line folding."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final, NamedTuple

BLANKS: Final = " \t"
"""YAML's white space (YAML 1.2.2 §5.5): NBSP, U+2028 and the rest of JavaScript's and
Python's white space are content."""
SEPARATION: Final = " \t\n"
"""White space and the line breaks that also separate tokens in a flow collection."""

_BLANK_RUN = re.compile("[ \t]*")
_BLANK_OR_INDICATOR = re.compile(r"[ \t,\[\]{}]")
_ESCAPE_OR_QUOTE = re.compile(r'["\\]')
_TOKEN_BREAK = re.compile(r"[:#,\]}]")
_INVALID_PLAIN_START = re.compile(r"[,\]}#|>%@`]")


def is_blank(text: str) -> bool:
    return not text.strip(SEPARATION)


def skip_blanks(text: str, start: int) -> int:
    found = _BLANK_RUN.match(text, start)
    return start if found is None else found.end()


def ends_token(text: str, index: int) -> bool:
    """Whether white space, a flow indicator or the end of ``text`` is at ``index``."""
    return index >= len(text) or _BLANK_OR_INDICATOR.match(text, index) is not None


def _blank_or_end(text: str, index: int) -> bool:
    return index >= len(text) or text[index] in BLANKS


def is_sequence_entry(text: str, start: int = 0) -> bool:
    """A ``-`` that a space, a tab or the end of the line follows (YAML 1.2.2 §6.2)."""
    return text.startswith("-", start) and _blank_or_end(text, start + 1)


def is_explicit_key(text: str, start: int = 0) -> bool:
    return text.startswith("?", start) and _blank_or_end(text, start + 1)


EXPLICIT_KEY_ERROR: Final = "YAML explicit keys (`?`) are not supported"
KEY_PROPERTY_ERROR: Final = "Mapping keys cannot carry an anchor, tag or alias"


def plain_start_error(text: str) -> str | None:
    """Why a plain scalar cannot start as ``text`` does, if so (YAML 1.2.2 §7.3.3). Quotes,
    node properties, flow collections and ``-``, ``?`` and ``:`` are handled where the node
    is read."""
    if _INVALID_PLAIN_START.match(text) is None:
        return None
    return f"Plain scalars cannot start with '{text[0]}', quote the text"


def closing_quote(text: str, quote: str, start: int) -> int:
    """Where the scalar whose content begins at ``start`` has its closing ``quote``, or -1."""
    if quote == "'":
        while (index := text.find("'", start)) != -1:
            if not text.startswith("'", index + 1):
                return index
            start = index + 2
        return -1
    while (found := _ESCAPE_OR_QUOTE.search(text, start)) is not None:
        if found.group() == '"':
            return found.start()
        start = found.start() + 2
    return -1


class Indicators(NamedTuple):
    """Where a line's comment starts and its first mapping separator is, or -1."""

    comment: int
    separator: int


def find_indicators(  # noqa: PLR0912 - one branch per indicator
    text: str, depth: int = 0, *, token_start: bool = True, after_json_node: bool = False
) -> Indicators:
    """The ``#`` that starts a comment in ``text`` and the first ``:`` before it that separates
    a mapping key outside quotes and flow collections.

    ``depth`` flow collections are open before ``text``. Without ``token_start`` it continues
    a plain scalar, whose quotes are text. ``after_json_node`` says it follows a quoted scalar
    or a flow collection, whose ``:`` needs no white space after it (YAML 1.2.2 §7.4.2)."""
    separator = -1
    index = 0
    while index < len(text):
        if not token_start:
            found = _TOKEN_BREAK.search(text, index)
            if found is None:
                break
            after_json_node = after_json_node and is_blank(text[index : found.start()])
            index = found.start()
        character = text[index]
        ends_json_key = after_json_node
        after_json_node = after_json_node and character in BLANKS
        if token_start and character in "'\"":
            index = closing_quote(text, character, index + 1)
            if index == -1:
                break
            token_start, after_json_node = False, True
        elif token_start and character in "&*!":
            # A name or a tag may hold ``:``; the token it belongs to is still to start.
            found = _BLANK_OR_INDICATOR.search(text, index + 1)
            index = (len(text) if found is None else found.start()) - 1
        elif character == "#" and (index == 0 or text[index - 1] in BLANKS):
            return Indicators(index, separator)
        elif token_start and character in "[{":
            depth += 1
        elif depth > 0 and character in "]}":
            depth -= 1
            token_start, after_json_node = False, True
        elif depth > 0 and character == ",":
            token_start = True
        elif character == ":" and (depth > 0 or _blank_or_end(text, index + 1)):
            if depth == 0 and separator == -1:
                separator = index
            token_start = depth == 0 or ends_json_key or ends_token(text, index + 1)
        elif token_start and text.startswith(("- ", "-\t"), index):
            pass
        elif character not in BLANKS:
            token_start = False
        index += 1
    return Indicators(-1, separator)


def strip_comment(text: str) -> str:
    comment = find_indicators(text).comment
    return (text if comment == -1 else text[:comment]).rstrip(BLANKS)


def fold_line_break(blank_lines: int) -> str:
    return " " if blank_lines == 0 else "\n" * blank_lines


def fold_flow_lines(text: str) -> str:
    """Folds the line breaks of a plain flow scalar: blanks around a break go, and blank
    lines between two lines become line breaks."""
    first, *rest = text.split("\n")
    if not rest:
        return text
    output = [first.rstrip(BLANKS)]
    blank_lines = 0
    for line in rest[:-1]:
        body = line.strip(BLANKS)
        if not body:
            blank_lines += 1
            continue
        output += (fold_line_break(blank_lines), body)
        blank_lines = 0
    output += (fold_line_break(blank_lines), rest[-1].lstrip(BLANKS))
    return "".join(output)


def ends_with_escape(text: str) -> bool:
    return (len(text) - len(text.rstrip("\\"))) % 2 == 1


def trim_folded_end(line: str, quote: str) -> str:
    """``line`` without the blanks before its break; an escaped one is content."""
    trimmed = line.rstrip(BLANKS)
    if len(trimmed) < len(line) and quote == '"' and ends_with_escape(trimmed):
        return line[: len(trimmed) + 1]
    return trimmed


def fold_quoted(lines: list[str]) -> str:
    """A quoted flow scalar's source from its lines, the first from its opening quote and the
    last through its closing one, each break folded as a block value's are."""
    quote = lines[0][0]
    output: list[str] = []
    current = lines[0]
    index = 1
    while index < len(lines):
        if quote == '"' and ends_with_escape(current):
            output.append(current[:-1])
        else:
            blank_lines = 0
            # The last line holds the closing quote, so it is never blank.
            while index < len(lines) - 1 and is_blank(lines[index]):
                blank_lines += 1
                index += 1
            output += (trim_folded_end(current, quote), fold_line_break(blank_lines))
        current = lines[index].lstrip(BLANKS)
        index += 1
    output.append(current)
    return "".join(output)


def _folded_parts(content: list[str]) -> Iterator[str]:
    blank_lines = 0
    previous_more_indented: bool | None = None
    for line in content:
        if not line:
            blank_lines += 1
            continue
        more_indented = line.startswith((" ", "\t"))
        hard_break = more_indented or previous_more_indented is True
        if previous_more_indented is None:
            yield "\n" * blank_lines
        elif blank_lines == 0:
            yield "\n" if hard_break else " "
        else:
            yield "\n" * (blank_lines + hard_break)
        yield line
        blank_lines = 0
        previous_more_indented = more_indented


def fold_block(content: list[str]) -> str:
    """A folded (``>``) block scalar's lines joined: a single break becomes a space except
    around more indented lines, and blank lines are kept."""
    return "".join(_folded_parts(content))
