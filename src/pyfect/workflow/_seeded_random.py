"""The seeded random source of ``activity.retry``'s durable schedules: Effect's
Mulberry32, seeded with ``Hash.string`` of a name, so a replay draws the same
numbers as the run it replays (and the same as Effect)."""

from __future__ import annotations

from pyfect._isaac import safe_int_of
from pyfect._string_hash import string_hash

_MASK = 0xFFFFFFFF


def _imul(a: int, b: int) -> int:
    return (a * b) & _MASK


class Mulberry32:
    """A ``RandomService`` whose draws depend only on ``seed``."""

    __slots__ = ("_state",)

    def __init__(self, seed: str) -> None:
        # JavaScript's int32 operations, on the same bits as unsigned 32-bit ones.
        self._state = string_hash(seed) & _MASK

    def next_double_unsafe(self) -> float:
        self._state = (self._state + 0x6D2B79F5) & _MASK
        state = self._state
        t = _imul(state ^ (state >> 15), 1 | state)
        t = ((t + _imul(t ^ (t >> 7), 61 | t)) & _MASK) ^ t
        return (t ^ (t >> 14)) / 4294967296

    def next_int_unsafe(self) -> int:
        return safe_int_of(self.next_double_unsafe())
