""".gitignore lines compiled to glob automata (Effect's ``IgnoreFile.ts``, gitignore half),
following Git's ``dir.c`` and ``wildmatch.c``."""

from __future__ import annotations

from dataclasses import dataclass

from pyfect.glob._compile import (
    GLOBSTAR,
    Char,
    Class,
    End,
    Literal,
    Node,
    Star,
    Token,
    char_range,
    make_wildcard,
)
from pyfect.glob._compile import (
    Any as AnyChar,
)


@dataclass(frozen=True, slots=True)
class GitRule:
    negated: bool
    directory_only: bool
    nodes: tuple[Node, ...]
    """Segment nodes relative to the scope, ending in ``End``."""


# Git's `isspace` leaves out vertical tab and form feed
GIT_CLASSES: dict[str, tuple[int, ...]] = {
    "alnum": (*char_range("0", "9"), *char_range("A", "Z"), *char_range("a", "z")),
    "alpha": (*char_range("A", "Z"), *char_range("a", "z")),
    "blank": (0x09, 0x09, 0x20, 0x20),
    "cntrl": (0x00, 0x1F, 0x7F, 0x7F),
    "digit": char_range("0", "9"),
    "graph": (0x21, 0x7E),
    "lower": char_range("a", "z"),
    "print": (0x20, 0x7E),
    "punct": (0x21, 0x2F, 0x3A, 0x40, 0x5B, 0x60, 0x7B, 0x7E),
    "space": (0x09, 0x0A, 0x0D, 0x0D, 0x20, 0x20),
    "upper": char_range("A", "Z"),
    "xdigit": (*char_range("0", "9"), *char_range("A", "F"), *char_range("a", "f")),
}


def _at(chars: list[str], index: int) -> str | None:
    return chars[index] if index < len(chars) else None


def _parse_class(chars: list[str], open: int) -> tuple[Class, int] | None:  # noqa: PLR0912
    """wildmatch's bracket parser: ``]`` first is a member; an unknown class name or an
    unclosed class aborts the match, so the caller drops the rule."""
    i = open + 1
    negated = _at(chars, i) in ("!", "^")
    if negated:
        i += 1
    ranges: list[int] = []
    char = _at(chars, i)
    previous: str | None = None
    while True:
        if char is None:
            return None
        if char == "\\":
            i += 1
            char = _at(chars, i)
            if char is None:
                return None
            ranges.extend(char_range(char, char))
        elif char == "-" and previous is not None and _at(chars, i + 1) not in (None, "]"):
            i += 1
            upper = chars[i]
            if upper == "\\":
                i += 1
                escaped = _at(chars, i)
                if escaped is None:
                    return None
                upper = escaped
            ranges.extend((ord(previous), ord(upper)))
            char = None
        elif char == "[" and _at(chars, i + 1) == ":":
            end = i + 2
            while _at(chars, end) not in (None, "]"):
                end += 1
            if _at(chars, end) is None:
                return None
            if end == i + 2 or chars[end - 1] != ":":
                # not a class name, so `[` is a member
                ranges.extend(char_range(char, char))
            else:
                members = GIT_CLASSES.get("".join(chars[i + 2 : end - 1]))
                if members is None:
                    return None
                ranges.extend(members)
                i = end
                char = None
        else:
            ranges.extend(char_range(char, char))
        previous = char
        i += 1
        char = _at(chars, i)
        if char == "]":
            return Class(tuple(ranges), negated), i


def _compile_segment(segment: str) -> Node | None:
    """One segment; ``**`` inside a segment is a plain ``*``."""
    chars = list(segment)
    tokens: list[Token] = []
    literal: list[str] = []
    magic = False
    i = 0
    while i < len(chars):
        char = chars[i]
        if char == "\\":
            if i + 1 == len(chars):
                return None
            i += 1
            literal.append(chars[i])
            tokens.append(Char(ord(chars[i])))
        elif char == "*":
            magic = True
            if not tokens or not isinstance(tokens[-1], Star):
                tokens.append(Star())
        elif char == "?":
            magic = True
            tokens.append(AnyChar())
        elif char == "[":
            parsed = _parse_class(chars, i)
            if parsed is None:
                return None
            magic = True
            tokens.append(parsed[0])
            i = parsed[1]
        else:
            literal.append(char)
            tokens.append(Char(ord(char)))
        i += 1
    return make_wildcard(tokens) if magic else Literal("".join(literal))


_ANY_SEGMENT = make_wildcard([Star()])

# The rule, not the automaton, restricts a trailing `/` to directories
_END = End(False)


def _trim_trailing_spaces(line: str) -> str:
    """Git's ``trim_trailing_spaces``: unescaped trailing spaces only."""
    space = -1
    i = 0
    while i < len(line):
        if line[i] == " ":
            if space == -1:
                space = i
        elif line[i] == "\\":
            i += 1
            if i == len(line):
                return line
            space = -1
        else:
            space = -1
        i += 1
    return line if space == -1 else line[:space]


def _split_segments(pattern: str) -> list[str]:
    """wildmatch reads an escaped ``\\/`` as a separator too."""
    segments = pattern.split("/")
    for i in range(len(segments) - 1):
        segment = segments[i]
        escapes = len(segment) - len(segment.rstrip("\\"))
        if escapes % 2 == 1:
            segments[i] = segment[:-1]
    return segments


def _parse_rule(line: str) -> GitRule | None:
    pattern = _trim_trailing_spaces(line)
    negated = pattern.startswith("!")
    if negated:
        pattern = pattern[1:]
    directory_only = pattern.endswith("/")
    if directory_only:
        pattern = pattern[:-1]
    if pattern == "":
        return None
    nodes: list[Node] = []
    if "/" not in pattern:
        # matches the name at any depth below the scope
        segment = _compile_segment(pattern)
        if segment is None:
            return None
        return GitRule(negated, directory_only, (GLOBSTAR, segment, _END))
    segments = _split_segments(pattern.removeprefix("/"))
    last = len(segments) - 1
    for i, segment in enumerate(segments):
        if segment in ("", "."):
            return None
        if segment == "**":
            if i == last:
                # a trailing `/**` matches everything inside, not the directory itself
                nodes.extend((_ANY_SEGMENT, GLOBSTAR))
            elif not nodes or nodes[-1] is not GLOBSTAR:
                nodes.append(GLOBSTAR)
            continue
        node = _compile_segment(segment)
        if node is None:
            return None
        nodes.append(node)
    nodes.append(_END)
    return GitRule(negated, directory_only, tuple(nodes))


def parse(source: str) -> list[GitRule]:
    """The rules of a ``.gitignore`` source, in order: blank lines, comments and malformed
    lines make none. Lines end at ``\\n`` (and a ``\\r`` before it) only, as in Git."""
    rules: list[GitRule] = []
    for raw in source.removeprefix("\ufeff").split("\n"):
        line = raw.removesuffix("\r")
        if line == "" or line.startswith("#"):
            continue
        rule = _parse_rule(line)
        if rule is not None:
            rules.append(rule)
    return rules
