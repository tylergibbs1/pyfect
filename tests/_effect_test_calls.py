"""Reads the tests an Effect TypeScript file registers with ``it`` or ``test``.

``registrations`` is what the title guard (``_effect_titles.py``) and the body guard
(``_effect_bodies.py``) see of an Effect file. It never leaves a test out for its shape: a call
whose title it can't read is a registration with no titles, which ``test_effect_titles.py`` pins
per file (``_effect_run_time_titles.py``), so a shape it misreads fails there instead of hiding
the file's titles from both guards.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from dataclasses import dataclass

PLACEHOLDER = "\0"
"""An interpolated or computed part of a title."""

_TESTED_BY = frozenset(
    {"effect", "live", "scoped", "scopedLive", "prop", "skip", "only", "todo", "fails"}
    | {"concurrent", "sequential"}
)
"""Members of vitest's and @effect/vitest's ``it`` that register a test titled by the call's
first argument. A chain with any other member is not a test: ``test.send(...)`` calls a method
of a local named ``test``."""
_CURRIED = frozenset({"each", "for", "skipIf", "runIf"})
"""Members whose call takes a table or a condition and returns the function the title is
passed to: ``it.each(table)("title", ...)``, ``it.skipIf(cond)("title", ...)``."""
_GROUPS = frozenset({"layer", "describe"})
"""Members that name a group of tests, like ``describe``, not a test."""
_EXTENDED = frozenset({"extend"})
"""Members that make a new ``it``: ``const withValue = it.extend(...)``."""

_CALLEE = r"(?<![\w.$]){names}((?:\s*\.\s*\w+)*)\s*[(`]"
_ALIAS = re.compile(
    r"(?<![\w.$])(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:it|test)(?:\.(?:"
    + "|".join(sorted(_TESTED_BY | _CURRIED | _EXTENDED))
    + r"))+\b(?!\.)"
)
_LITERAL_OR_COMMENT = re.compile(r"[\"'`/]")
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_OPERATOR_BEFORE_REGEX = frozenset("(,=:[!&|?{};+-*%<>~^")
_KEYWORD_BEFORE_REGEX = re.compile(r"(?<![\w$])(?:return|typeof|case|in|of|yield|await)$")


@dataclass(frozen=True)
class Registration:
    """One test an Effect file registers."""

    titles: tuple[str, ...]
    """The title, with interpolated and computed parts as ``PLACEHOLDER``; both titles of
    ``cond ? "a" : "b"``; none when the title is computed at run time (``it(name, ...)``)."""
    expression: str
    """The title argument's source on one line, or the call's when there is no title argument
    (``it.skipIf(cond)`` with no second call)."""
    text: str
    """The call's source from ``it`` to its closing parenthesis (the second call's, for a
    curried member such as ``it.each``)."""


def skip_string(text: str, start: int) -> int:
    """The index after the quoted string or template opening at ``start``; ``start + 1`` for a
    quote that isn't closed on its line, which is text (an apostrophe in JSX), not a string."""
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
        elif char == quote:
            return index + 1
        elif char == "\n" and quote != "`":
            return start + 1
        elif quote == "`" and text.startswith("${", index):
            index = skip_balanced(text, index + 1)
        else:
            index += 1
    return index


def _regex_can_open(text: str, start: int) -> bool:
    """Whether a ``/`` at ``start`` opens a regex literal: it follows an operator or a keyword
    (comments between don't count), or starts the text, where a division would follow an
    operand."""
    before = text[max(0, start - 400) : start].rstrip()
    while (uncommented := _without_last_comment(before)) != before:
        before = uncommented
    if not before or before[-1] in _OPERATOR_BEFORE_REGEX:
        return True
    return _KEYWORD_BEFORE_REGEX.search(before[-7:]) is not None


_LAST_LINE_COMMENT = re.compile(r"(?:^|\n)[ \t]*//[^\n]*$")


def _without_last_comment(before: str) -> str:
    """``before`` without the comment it ends with: a ``//`` line or a ``/* */`` block."""
    if before.endswith("*/") and (opening := before.rfind("/*")) >= 0:
        return before[:opening].rstrip()
    return _LAST_LINE_COMMENT.sub("", before).rstrip()


def skip_regex(text: str, start: int) -> int:
    """The index after the regex literal opening at ``start``, or ``start`` when the ``/`` there
    is a division (what precedes it is an operand) or not a literal on one line."""
    if text[start] != "/" or text.startswith(("//", "/*"), start):
        return start
    if not _regex_can_open(text, start):
        return start
    in_class = False
    index = start + 1
    while index < len(text) and text[index] != "\n":
        char = text[index]
        if char == "\\":
            index += 1
        elif char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(text) and text[index].isalpha():
                index += 1
            return index
        index += 1
    return start


def _skip_comment(text: str, start: int) -> int:
    """The index after the comment opening at ``start``, or ``start`` when none opens there."""
    if text.startswith("//", start):
        end = text.find("\n", start)
        return len(text) if end < 0 else end
    if text.startswith("/*", start):
        end = text.find("*/", start + 2)
        return len(text) if end < 0 else end + 2
    return start


def skip_balanced(text: str, start: int) -> int:
    """The index after the bracket opening at ``start``, skipping strings, regex literals and
    comments."""
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char in "\"'`":
            index = skip_string(text, index)
            continue
        if char == "/":
            end = max(skip_regex(text, index), _skip_comment(text, index))
            if end > index:
                index = end
                continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return index


def _code_only(source: str) -> str:
    """``source`` with every string, regex literal and comment blanked to spaces, so offsets
    still point into ``source``: an ``it(`` inside one is not a call."""
    out: list[str] = []
    index = 0
    while match := _LITERAL_OR_COMMENT.search(source, index):
        start = match.start()
        out.append(source[index:start])
        if match.group() == "/":
            end = max(skip_regex(source, start), _skip_comment(source, start), start + 1)
        else:
            end = skip_string(source, start)
        # The opening quote stays: ``it.each`table`(...)`` is still a call.
        out.append(source[start] + re.sub(r"[^\n]", " ", source[start + 1 : end]))
        index = end
    out.append(source[index:])
    return "".join(out)


def _literal(text: str, start: int) -> tuple[str, int]:
    """A string literal's text with interpolations as ``PLACEHOLDER``, and its end."""
    quote = text[start]
    out: list[str] = []
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            out.append(text[index : index + 2])
            index += 2
        elif char == quote:
            return _ESCAPE.sub(r"\1", "".join(out)), index + 1
        elif quote == "`" and text.startswith("${", index):
            index = skip_balanced(text, index + 1)
            out.append(PLACEHOLDER)
        else:
            out.append(char)
            index += 1
    return "".join(out), index


def _top_level(source: str, start: int, end: int, wanted: str) -> Iterator[int]:
    """The offsets in ``source[start:end]`` of the characters in ``wanted`` outside brackets,
    strings and comments (``?.`` and ``??`` are not a ``?``)."""
    index = start
    while index < end:
        char = source[index]
        if char in "\"'`":
            index = skip_string(source, index)
        elif char in "([{":
            index = skip_balanced(source, index)
        elif (comment := _skip_comment(source, index)) > index:
            index = comment
        elif char == "?" and source[index + 1 : index + 2] in ("?", "."):
            index += 2
        else:
            if char in wanted:
                yield index
            index += 1


def _concatenation(source: str, start: int, end: int) -> str | None:
    """The title ``source[start:end]`` spells as literals joined by ``+``, any other operand as
    ``PLACEHOLDER``; None when no operand is a literal."""
    cuts = [start - 1, *_top_level(source, start, end, "+"), end]
    parts: list[str] = []
    for left, right in itertools.pairwise(cuts):
        piece = source[left + 1 : right].strip()
        if piece[:1] in ('"', "'", "`") and skip_string(piece, 0) == len(piece):
            parts.append(_literal(piece, 0)[0])
        else:
            parts.append(PLACEHOLDER)
    return "".join(parts) if any(part != PLACEHOLDER for part in parts) else None


def _titles(source: str, start: int, end: int) -> tuple[str, ...]:
    """The titles the argument ``source[start:end]`` spells: one concatenation, or both
    branches of a conditional; none when it is computed otherwise."""
    question = next(_top_level(source, start, end, "?"), None)
    if question is None:
        branches = [(start, end)]
    elif (colon := next(_top_level(source, question + 1, end, ":"), None)) is not None:
        branches = [(question + 1, colon), (colon + 1, end)]
    else:
        return ()
    titles = [_concatenation(source, left, right) for left, right in branches]
    return tuple(title for title in titles if title is not None) if None not in titles else ()


def _argument_end(source: str, start: int) -> int:
    """The end of the argument starting at ``start``: its ``,`` or the call's ``)``."""
    return next(_top_level(source, start, len(source), ",)"), len(source))


def _skip_call(source: str, opening: int) -> int:
    """The index after the call or tagged template opening at ``opening``."""
    if source[opening] == "`":
        return skip_string(source, opening)
    return skip_balanced(source, opening)


def _skip_space(source: str, index: int) -> int:
    while index < len(source) and source[index].isspace():
        index += 1
    return index


def _members(callee: re.Match[str]) -> list[str]:
    """The members a ``_CALLEE`` match chains: ``["effect", "each"]`` for ``it.effect.each(``,
    also when the chain spans lines."""
    return [member.strip() for member in callee.group(1).split(".")[1:]]


def _aliases(code: str) -> list[str]:
    """Names a file binds to an ``it`` it derived: ``const itNode = it.skipIf(isBun)``."""
    return [match.group(1) for match in _ALIAS.finditer(code)]


def registrations(source: str) -> Iterator[Registration]:
    """Every test one TypeScript file registers with ``it``, ``test`` or a name bound to a
    derived ``it``, each with its titles, none for a title computed at run time."""
    code = _code_only(source)
    names = "|".join(re.escape(name) for name in ("it", "test", *_aliases(code)))
    for match in re.finditer(_CALLEE.format(names=f"(?:{names})"), code):
        members = _members(match)
        if any(member in _GROUPS for member in members) or not all(
            member in _TESTED_BY or member in _CURRIED for member in members
        ):
            continue
        if code[max(0, match.start() - 20) : match.start()].rstrip().endswith("="):
            continue  # const itNode = it.skipIf(isBun): the alias's calls are the tests
        opening = match.end() - 1
        if any(member in _CURRIED for member in members):
            # it.each(table)("title", ...): the table or condition is the first call.
            after = _skip_space(source, _skip_call(source, opening))
            if source[after : after + 1] != "(":
                text = source[match.start() : after]
                yield Registration((), " ".join(text.split()), text)
                continue
            opening = after
        elif source[opening] == "`":
            continue  # a tagged template ``test`...``` is a string, not a call
        start = _skip_space(source, opening + 1)
        end = _argument_end(source, start)
        yield Registration(
            _titles(source, start, end),
            " ".join(source[start:end].split()),
            source[match.start() : _skip_call(source, opening)],
        )


def unknown_members(source: str) -> Iterator[str]:
    """Each ``it`` member chain in one file that is neither a test, a group nor ``extend``:
    ``it.next()`` on an iterator named ``it``, or a member vitest gained that
    ``registrations`` would wrongly take for no test."""
    known = _TESTED_BY | _CURRIED | _GROUPS | _EXTENDED
    for match in re.finditer(_CALLEE.format(names="it"), _code_only(source)):
        if not set(members := _members(match)) <= known:
            yield ".".join(["it", *members])


def calls_in_source(source: str) -> Iterator[tuple[str, str]]:
    """Each title of the tests in one TypeScript file, with its test's text."""
    for registration in registrations(source):
        for title in registration.titles:
            yield title, registration.text


def titles_in_source(source: str) -> Iterator[str]:
    """The titles of the tests in one TypeScript file."""
    for title, _ in calls_in_source(source):
        yield title
