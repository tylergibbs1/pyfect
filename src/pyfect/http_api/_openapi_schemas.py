"""The JSON Schemas of an OpenAPI document, compiled together so they
share ``components.schemas`` (Effect's ``OpenApi`` schema operations).

``schema(node)`` gives a dict filled in by ``compile``; ``properties``
gives each property of an object schema (a parameter or a header) to a
function once compiled.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from pyfect import schema as S
from pyfect.http import multipart
from pyfect.http_api import schema as api_schema
from pyfect.json_schema import MultiDocument, to_multi_document_open_api_3_1
from pyfect.schema import ast
from pyfect.schema._jsonschema._annotations import Options, ReferencePolicy
from pyfect.schema._jsonschema._compile import Compiler
from pyfect.schema._jsonschema._merge import compact_enums
from pyfect.schema._jsonschema._references import References, encoded_node
from pyfect.schema._to_codec_json import to_codec_json_asts
from pyfect.schema.transformation import Transformation, passthrough

type Json = dict[str, Any]
type ApplyProperty = Callable[[str, bool, Json], None]

_BINARY = S.String.annotate(format="binary").__codec__().ast
_STRING = S.String.__codec__().ast
_PASSTHROUGH: Transformation[object, object] = passthrough()


@dataclass(frozen=True, slots=True)
class _Schema:
    node: ast.AST
    target: Json


@dataclass(frozen=True, slots=True)
class _Properties:
    members: tuple[ast.Objects, ...]
    """The members of a union, or the one struct."""
    apply: ApplyProperty


class SchemaOps:
    __slots__ = ("_ops",)

    def __init__(self) -> None:
        self._ops: list[_Schema | _Properties] = []

    def schema(self, node: ast.AST, encoding: str = "Json") -> Json:
        """The schema of a body of ``node`` sent with ``encoding``."""
        # Text bodies remain strings even when an opaque schema compiles to {}.
        target: Json = {"type": "string"} if encoding == "Text" else {}
        self._ops.append(_Schema(_encoding_node(node, encoding), target))
        return target

    def properties(
        self,
        node: ast.AST,
        apply: ApplyProperty,
        select: Callable[[str], bool] | None = None,
    ) -> None:
        """Each property of ``node``'s encoded object (those ``select``
        keeps) to ``apply(name, optional, schema)``. A union of objects has every property
        some member accepts, optional unless all of them require it."""
        members = tuple(
            ast.Objects(
                tuple(p for p in member.properties if select is None or select(str(p.name)))
            )
            for member in _resolve_members(node)
        )
        self._ops.append(_Properties(members, apply))

    def compile(
        self,
        components: Json,
        include: Callable[[str], bool] | None,
        policy: ReferencePolicy | None,
    ) -> None:
        if not self._ops:
            return
        schema_ops = [op for op in self._ops if isinstance(op, _Schema)]
        derived = iter(to_codec_json_asts([op.node for op in schema_ops]))
        nodes = [
            node
            for op in self._ops
            for node in ((next(derived),) if isinstance(op, _Schema) else op.members)
        ]
        compiler = Compiler(References(nodes, policy), Options("error", False, include))
        roots = [compiler.recur(node, []) for node in nodes]
        out, definitions = compiler.finish(roots)
        document = to_multi_document_open_api_3_1(
            MultiDocument("draft-2020-12", tuple(out), definitions)
        )
        schemas = iter(document.schemas)
        for op in self._ops:
            if isinstance(op, _Schema):
                op.target.update(next(schemas))
                continue
            for name, optional, schema in _joined([_Member(m, next(schemas)) for m in op.members]):
                op.apply(name, optional, schema)
        components.update(document.definitions)


def _encoded_optional(p: ast.PropertySignature) -> bool:
    if p.encoded_optional is not None:
        return p.encoded_optional
    return p.optional or p.default is not None or p.type.flip().optional_key


@dataclass(frozen=True, slots=True)
class _Member:
    node: ast.Objects
    schema: Json

    def properties(self) -> Iterator[tuple[ast.PropertySignature, Json]]:
        compiled = cast("Json", self.schema.get("properties", {}))
        return ((p, compiled[str(p.name)]) for p in self.node.properties)


def _joined(members: Sequence[_Member]) -> Iterator[tuple[str, bool, Json]]:
    """The name of each property of ``members``, whether it is optional, and its schema."""
    if len(members) == 1:
        yield from ((str(p.name), _encoded_optional(p), s) for p, s in members[0].properties())
        return
    found: dict[str, list[tuple[bool, Json]]] = {}
    for member in members:
        for p, schema in member.properties():
            accepted = found.setdefault(str(p.name), [])
            # A member that forbids the property is like one without it.
            if not isinstance(_resolve(p.type), ast.Never):
                accepted.append((_encoded_optional(p), schema))
    for name, accepted in found.items():
        if accepted:
            required = len(accepted) == len(members) and not any(o for o, _ in accepted)
            yield name, not required, _any_of([schema for _, schema in accepted])


def _any_of(schemas: Sequence[Json]) -> Json:
    """The union of ``schemas``, as the compiler writes a union of what they are of."""
    unique: list[Json] = []
    for schema in schemas:
        if schema not in unique:
            unique.append(schema)
    if len(unique) == 1:
        return unique[0]
    return compact_enums(unique) or {
        "anyOf": [m for s in unique for m in (s["anyOf"] if s.keys() == {"anyOf"} else [s])]
    }


def _resolve(node: ast.AST) -> ast.AST:
    node = encoded_node(node)
    while isinstance(node, ast.Suspend):
        node = encoded_node(node.target)
    return node


def _resolve_members(node: ast.AST) -> tuple[ast.Objects, ...]:
    """The objects of a union, or the one object; none when a member is something else."""
    node = _resolve(node)
    members = [_resolve(t) for t in node.types] if isinstance(node, ast.Union) else [node]
    objects = tuple(m for m in members if isinstance(m, ast.Objects))
    return objects if len(objects) == len(members) else ()


def _encoding_node(node: ast.AST, encoding: str) -> ast.AST:
    match encoding:
        case "Uint8Array":
            return _BINARY
        case "Text":
            return _STRING if isinstance(node, ast.Declaration) and node.encoding is None else node
        case "Multipart":
            return _files_as_binary(api_schema.documented_node(node))
        case _:
            return node


_PERSISTED_FILE = multipart.PersistedFileSchema.__codec__().ast
_PERSISTED_FILE_CODEC = (_PERSISTED_FILE.annotations or {})["to_codec_json"]


def _is_persisted_file(node: ast.AST) -> bool:
    """A file, or a schema decoding to one (``SingleFileSchema``): the
    file's declaration, whatever its encoding and annotations."""
    return (
        isinstance(node, ast.Declaration)
        and (node.annotations or {}).get("to_codec_json") is _PERSISTED_FILE_CODEC
    )


def _files_as_binary(node: ast.AST) -> ast.AST:
    """``node`` with each persisted file a binary string."""
    if _is_persisted_file(node):
        return _BINARY
    match node:
        case ast.Objects():
            return replace(
                node,
                properties=tuple(
                    replace(p, type=_files_as_binary(p.type)) for p in node.properties
                ),
            )
        case ast.Arrays():
            return replace(
                node,
                elements=tuple(replace(e, type=_files_as_binary(e.type)) for e in node.elements),
                rest=tuple(_files_as_binary(r) for r in node.rest),
            )
        case ast.Union():
            return replace(node, types=tuple(_files_as_binary(t) for t in node.types))
        case ast.Class(side="decode"):
            return _class_files_as_binary(node)
        case _:
            return node


def _class_files_as_binary(node: ast.Class) -> ast.AST:
    """A class read from its fields with each file a binary string: a link the document
    follows, so the struct keeps the class's name (``<identifier>Encoded``)."""
    fields = _files_as_binary(node.shape.fields)
    return node if fields is node.shape.fields else ast.decode_to(fields, node, _PASSTHROUGH)


__all__ = ["SchemaOps"]
