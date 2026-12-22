"""A frame over a parser's size limit, read as it passes by: what names the message it holds is
kept, the rest is not, so a frame of any size costs no memory."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field

from pyfect.encoding.schema_binary import _layout as L
from pyfect.encoding.schema_binary import _wire as W
from pyfect.encoding.schema_binary._decode import decode_value
from pyfect.encoding.schema_binary._fingerprint import Mode
from pyfect.encoding.schema_binary._reader import Reader

_MAX_NAME = 1024
"""The longest name read, in bytes: a longer one would be kept for a peer that never ends it."""

type _Search = Generator[tuple[int, int], bytes, PassedOver]
"""Yields how many bytes to pass over and how many to send back after them."""


@dataclass(frozen=True, slots=True)
class PassedOver:
    """What stands for a frame over the limit: the literals of its union member (its ``_tag``)
    and the field that names it."""

    known: dict[str, object]


class Unnamed(Exception):
    """The frame does not say what it is for."""


def _uvarint(over: int) -> Generator[tuple[int, int], bytes, int]:
    value = 0
    for i in range(10):
        b = (yield (over if i == 0 else 0), 1)[0]
        value |= (b & 0x7F) << (7 * i)
        if b < 0x80:
            return value
    raise Unnamed


def _search(layout: L.Layout, mode: Mode, names: frozenset[str]) -> _Search:
    if not isinstance(layout, L.UnionLayout) or not mode.positional:
        raise Unnamed
    head = bytes((mode.envelope,)) + mode.fingerprint
    if (yield 0, len(head)) != head:
        raise Unnamed
    index = yield from _uvarint(0)
    if index >= len(layout.by_pos):
        raise Unnamed
    member = layout.by_pos[index]
    struct = member.layout
    if member.variant is None or not isinstance(struct, L.StructLayout):
        raise Unnamed
    present = yield 0, (struct.optional_count + 7) >> 3
    optional_index = 0
    over = 0
    for f in struct.fields:
        if f.optional:
            here = present[optional_index >> 3] & (1 << (optional_index & 7))
            optional_index += 1
            if not here:
                continue
        if f.inline:
            raise Unnamed
        size = yield from _uvarint(over)
        if f.name not in names:
            over = size
            continue
        if size > _MAX_NAME:
            raise Unnamed
        reader = Reader((yield 0, size), 0, size, {}, mode.positional)
        try:
            name = decode_value(f.layout, reader)
        except W.IssueError as error:
            raise Unnamed from error
        literals = {str(key): literal for key, literal in member.variant.sentinels}
        return PassedOver({**literals, f.name: name})
    raise Unnamed


@dataclass(slots=True, eq=False)
class Passing:
    """One frame on its way past, ``left`` bytes of it still to come."""

    layout: L.Layout
    mode: Mode
    names: frozenset[str]
    left: int
    _search: _Search | None = field(init=False)
    _over: int = field(init=False)
    _wanted: int = field(init=False)
    _kept: bytearray = field(default_factory=bytearray)

    def __post_init__(self) -> None:
        self._search = _search(self.layout, self.mode, self.names)
        self._over, self._wanted = next(self._search)

    def feed(self, buf: bytes, pos: int) -> tuple[int, PassedOver | None]:
        """Takes the frame's bytes from ``buf`` at ``pos``: where they end, and what stands for
        the frame once its name is read. Raises ``Unnamed`` as soon as it is known to have none."""
        end = min(len(buf), pos + self.left)
        self.left -= end - pos
        found = None
        while self._search is not None:
            start = min(end, pos + self._over)
            self._over -= start - pos
            pos = min(end, start + self._wanted - len(self._kept))
            self._kept += buf[start:pos]
            if self._over or len(self._kept) < self._wanted:
                if self.left:
                    break
                raise Unnamed
            found = self._resume(self._search)
        return end, found

    def _resume(self, search: _Search) -> PassedOver | None:
        kept = bytes(self._kept)
        self._kept.clear()
        try:
            self._over, self._wanted = search.send(kept)
        except StopIteration as named:
            self._search = None
            return named.value
        return None
