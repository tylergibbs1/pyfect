"""Path helpers of find-my-way."""

from __future__ import annotations

import re

_DUPLICATE_SLASHES = re.compile(r"//+")


def remove_duplicate_slashes(path: str) -> str:
    return _DUPLICATE_SLASHES.sub("/", path) if "//" in path else path


def trim_last_slash(path: str) -> str:
    return path[:-1] if len(path) > 1 and path.endswith("/") else path


def closing_parenthesis(path: str, index: int) -> int:
    """The index of the ``)`` closing the ``(`` at ``index``; ``\\`` skips
    a character. Unbalanced parentheses raise ``TypeError``."""
    depth = 1
    while index < len(path):
        index += 1
        char = path[index : index + 1]
        if char == "\\":
            index += 1
            continue
        if char == ")":
            depth -= 1
        elif char == "(":
            depth += 1
        if depth == 0:
            return index
    raise TypeError(f'Invalid regexp expression in "{path}"')


def trim_regex_anchors(regex: str) -> str:
    """``(^...$)`` without its ``^`` and ``$``."""
    if regex[1:2] == "^":
        regex = regex[0] + regex[2:]
    if regex[-2:-1] == "$":
        regex = regex[:-2] + regex[-1]
    return regex


def lower(path: str) -> str:
    """``path`` in lower case, as long as it was: offsets into it also slice the original
    path. "İ" (U+0130), the only character that lower-cases to two, is kept, as in Unicode's
    simple case folding. The path is lower-cased as a whole, because "Σ" depends on the
    characters around it."""
    lowered = path.lower()
    if len(lowered) == len(path):
        return lowered
    parts: list[str] = []
    start = 0
    for part in path.split("İ"):
        parts.append(lowered[start : start + len(part)])
        start += len(part) + 2
    return "İ".join(parts)
