"""A template of plain ``String``, ``Number`` and ``Literal`` parts split in one
right-to-left scan (Effect's ``internal/schema/templateLiteral``): the fallback
that bounds ``segment`` when its backtracking runs out of attempts.

Each part is a step, and each step keeps only the boundaries the next input
position needs, so the scan visits each step once per character. A boundary is
the end of a segment and the boundaries after it; each step answers the
furthest boundary that can still match the rest of the template, so segments
are as long as they can be, as the backtracking split makes them.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence

type Boundary = tuple[int, Boundary | None]
"""The end of a segment, and the boundaries of the segments after it."""
type Match = Boundary | None
type Step = Callable[[str, Match, int, str], Match]
"""``(character, suffix, position, input)``: the match left of ``position``."""


def _number_step() -> Step:
    # Each value is the furthest boundary that can still match the rest of the
    # template. The digit runs follow FINITE_PATTERN.
    exponent_digits: Match = None
    signed_exponent_digits: Match = None
    exponent: Match = None
    fraction: Match = None
    unsigned: Match = None
    finish: Match = None

    def step(char: str, suffix: Match, _pos: int, _input: str) -> Match:
        nonlocal exponent_digits, signed_exponent_digits, exponent, fraction, unsigned, finish
        if "0" <= char <= "9":
            # Extending a run leaves a longer capture than finishing on this digit.
            exponent_digits = signed_exponent_digits = exponent_digits or finish
            fraction = fraction or exponent or finish
            match = unsigned = unsigned or exponent or finish
            exponent = None
        else:
            sign = char in ("+", "-")
            decimal = fraction if char == "." else None
            match = unsigned if sign else decimal
            unsigned = decimal
            exponent = signed_exponent_digits if char in ("e", "E") else None
            signed_exponent_digits = exponent_digits if sign else None
            exponent_digits = fraction = None
        finish = suffix
        return match

    return step


def _boundary(_char: str, suffix: Match, pos: int, _input: str) -> Match:
    return None if suffix is None else (pos, suffix)


def _literal_step(literal: str) -> Step:
    # The suffix that starts one literal-width after each position.
    pending: deque[Match] = deque([None] * len(literal))

    def step(_char: str, suffix: Match, pos: int, input: str) -> Match:
        pending.append(suffix)
        match = pending.popleft()
        return match if input.startswith(literal, pos) else None

    return step


def _string_step() -> Step:
    longest: list[Match] = [None]

    def step(_char: str, suffix: Match, _pos: int, _input: str) -> Match:
        if longest[0] is None:
            longest[0] = suffix
        return longest[0]

    return step


def make_steps(literals: Sequence[str | None], numbers: Sequence[bool]) -> list[Step]:
    """Fresh steps for one scan of a template whose part ``i`` is the literal
    ``literals[i]``, a number when ``numbers[i]``, else any string."""
    steps: list[Step] = []
    for i in range(len(literals) - 1, -1, -1):
        steps.append(_boundary)
        literal = literals[i]
        if literal is not None:
            steps.append(_literal_step(literal))
        elif numbers[i]:
            steps.append(_number_step())
        else:
            steps.append(_string_step())
    return steps


def segment(steps: Sequence[Step], input: str) -> list[str] | None:
    """``input`` split into one segment per part, or ``None``."""
    # Read backwards so each step already knows which suffix it can leave.
    end = len(input)
    match: Match = None
    for pos in range(end, -1, -1):
        match = (end, None) if pos == end else None
        char = input[pos] if pos < end else ""
        for step in steps:
            match = step(char, match, pos, input)
    if match is None:
        return None
    out: list[str] = []
    start = 0
    position, rest = match
    while rest is not None:
        out.append(input[start:position])
        start = position
        position, rest = rest
    return out
