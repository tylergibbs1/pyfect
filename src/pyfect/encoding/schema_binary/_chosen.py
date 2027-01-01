"""Keeping the schema pass's choice of union member for the binary layer
(Effect's ``trackUnionMembers``).

A check or a transformation can tell apart members whose encoded values have
the same shape, so the writer cannot find the member from the encoded value
alone. The schema pass therefore hands each value of such a union over as a
container that says which member wrote it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from typing import Any, cast

from pyfect._json_text import STRINGIFY_ERRORS, parse, stringify
from pyfect.encoding.schema_binary import _layout as L
from pyfect.encoding.schema_binary._compile import resolve
from pyfect.schema import ast
from pyfect.schema import transformation as T
from pyfect.schema._codec_derivation import CodecDerivation
from pyfect.schema._codec_links import UNKNOWN_TO_JSON


class Chosen:
    """An encoded container that remembers the union member it was written by."""

    member: L.UnionCandidate


class _ChosenMapping(Chosen, dict[object, object]):
    __slots__ = ()


class _ChosenList(Chosen, list[object]):
    __slots__ = ()


class _ChosenTuple(Chosen, tuple[object, ...]):
    __slots__ = ()


def _json_gives_back(value: object) -> bool:
    try:
        return parse(stringify(value)) == value
    except STRINGIFY_ERRORS:
        return False


def _choose(value: object, member: L.UnionCandidate) -> object:
    """``value`` as written by ``member``. Only containers can have another
    member's shape, and one JSON would change (it holds a ``datetime``, say)
    still goes to a member that keeps it."""
    match value:
        case Mapping():
            chosen = _ChosenMapping(cast("Mapping[object, object]", value))
        case list():
            chosen = _ChosenList(cast("list[object]", value))
        case tuple():
            chosen = _ChosenTuple(cast("tuple[object, ...]", value))
        case _:
            return value
    opaque = isinstance(member, L.UnionMember) and member.layout.kind == "json"
    if opaque and not _json_gives_back(cast("object", value)):
        return cast("object", value)
    chosen.member = member
    return chosen


def _same(value: object) -> object:
    return value


@dataclass(frozen=True, slots=True, eq=False)
class _Written(ast.Unknown):
    """What a member's encoder ends in once it says which member it is. The
    walks that read a schema's encoded side still find the member's own."""

    encoder: ast.AST

    def _to_type(self) -> ast.AST:
        return self.encoder.to_type()


def _choosing(encoder: ast.AST, member: L.UnionCandidate) -> ast.AST:
    if isinstance(encoder, ast.Suspend) and encoder.encoding is None:
        return replace(encoder, thunk=lambda: _choosing(encoder.target, member))

    def remember(value: object) -> object:
        return _choose(value, member)

    written = T.transform(decode=remember, encode=_same)
    return ast.decode_to(encoder, _Written(encoder), written)


def _fields_of(union: ast.Union) -> dict[str, Any]:
    return {f.name: getattr(union, f.name) for f in fields(ast.Union) if f.init}


@dataclass(frozen=True, slots=True, eq=False)
class _ChoosingUnion(ast.Union):
    """A union that encodes as it did, each value marked with its member."""

    members: tuple[L.UnionCandidate | None, ...] = field(kw_only=True)
    """Each type's row; ``None`` for one no other member's values look like."""

    def _plain(self) -> ast.Union:
        return ast.Union(**_fields_of(self))

    def _flip(self) -> ast.Union:
        flipped = cast("ast.Union", self._plain().flip())
        types = tuple(
            encoder if member is None else _choosing(encoder, member)
            for encoder, member in zip(flipped.types, self.members, strict=True)
        )
        return replace(flipped, types=types)

    def _to_type(self) -> ast.Union:
        return cast("ast.Union", self._plain().to_type())


type Overlapping = Mapping[tuple[ast.AST, ...], L.UnionLayout]


class _Chooser(CodecDerivation):
    opaque = UNKNOWN_TO_JSON

    def __init__(self, overlapping: Overlapping) -> None:
        super().__init__()
        self._overlapping = overlapping
        self._nested: dict[tuple[ast.AST, L.UnionLayout], ast.AST] = {}
        self.suspends: list[ast.Suspend] = []

    def _leaf(self, node: ast.AST) -> ast.AST:
        if isinstance(node, ast.Declaration):
            return node._map(self)  # pyright: ignore[reportPrivateUsage]
        return node

    def _priority(self, encoded: ast.AST) -> int:
        return 0

    def _step(self, node: ast.AST) -> ast.AST:
        out = super()._step(node)
        if isinstance(out, ast.Suspend):
            self.suspends.append(out)
        return out

    def _union(self, node: ast.Union) -> ast.Union:
        encoded = ast.to_encoded(node)
        layout = self._overlapping.get(encoded.types) if isinstance(encoded, ast.Union) else None
        return super()._union(node) if layout is None else self._members_of(node, layout)

    def _members_of(self, node: ast.Union, layout: L.UnionLayout) -> ast.Union:
        rows: dict[ast.AST | None, L.UnionCandidate] = {v.ast: v for v in layout.variants}
        rows |= {m.ast: m for m in layout.others if m.layout.kind in ("struct", "array", "json")}
        types = tuple(self._member(t, layout) for t in node.types)
        members = tuple(rows.get(resolve(ast.to_encoded(t))) for t in node.types)
        return _ChoosingUnion(**_fields_of(replace(node, types=types)), members=members)

    def _member(self, node: ast.AST, layout: L.UnionLayout) -> ast.AST:
        """A member of the union ``layout`` writes. One that is a union itself
        has no layout of its own there: its members are ``layout``'s."""
        if not isinstance(resolve(ast.to_encoded(node)), ast.Union):
            return self(node)
        nested = self._nested.get((node, layout))
        if nested is None:
            nested = self._nested[node, layout] = self._nested_union(node, layout)
        return nested

    def _nested_union(self, node: ast.AST, layout: L.UnionLayout) -> ast.AST:
        if node.encoding is not None:
            *init, last = node.encoding
            link = ast.Link(self._member(last.to, layout), last.transformation)
            return replace(node, encoding=(*init, link))
        match node:
            case ast.Union():
                return self._members_of(node, layout)
            case ast.Suspend():
                suspend = replace(node, thunk=lambda: self._member(node.target, layout))
                self.suspends.append(suspend)
                return suspend
            case _:
                return self(node)


def keep_choices(root: ast.AST, overlapping: Overlapping) -> ast.AST:
    """``root``, encoding each value of an ``overlapping`` union as a
    ``Chosen`` container. Decoding is unchanged."""
    if not overlapping:
        return root
    chooser = _Chooser(overlapping)
    out = chooser(root)
    # A union tries a suspended member on any input until its target is made,
    # and compiling the layout had made those of ``root``.
    for suspend in chooser.suspends:
        assert suspend.target is not None
    return out


__all__ = ["Chosen", "keep_choices"]
