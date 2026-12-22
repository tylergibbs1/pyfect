"""Which keys of a params, query, headers or bodyless payload schema hold a ``Redacted``
(Effect's ``http-api/internal/redactedKeys``). ``api`` alone asks, for the client and the
server."""

from __future__ import annotations

from typing import cast

from pyfect.schema import Top, ast

_REDACTED_ID = "effect/schema/Redacted"


def redacted_keys(schema: Top | None) -> tuple[str, ...] | None:
    """The wire keys of ``schema`` whose values hold a ``Redacted``; ``None`` when one does
    but the wire keys are unknown, so the caller redacts every value. They are known for a
    struct or a schema class whose keys are encoded as they are."""
    if schema is None:
        return ()
    node = schema.__codec__().ast
    struct = _wire_struct(node)
    if struct is None:
        return None if _holds_redacted(node, {}) else ()
    if any(_holds_redacted(signature.type, {}) for signature in struct.index_signatures):
        return None
    return tuple(str(p.name) for p in struct.properties if _holds_redacted(p.type, {}))


def _wire_struct(node: ast.AST) -> ast.Objects | None:
    if node.encoding is not None:
        return None
    if isinstance(node, ast.Class) and node.side == "decode":
        return _wire_struct(node.shape.fields)
    return node if isinstance(node, ast.Objects) else None


def _holds_redacted(node: ast.AST, seen: dict[int, ast.AST]) -> bool:
    """A ``Redacted`` is in ``node``, or in what it decodes from: a transformation may turn
    the ``Redacted`` into a plain value, whose wire form is as secret."""
    if id(node) in seen:
        return False
    seen[id(node)] = node
    return (
        _is_redacted(node)
        or any(_holds_redacted(child, seen) for child in node.children())
        or any(_holds_redacted(link.to, seen) for link in node.encoding or ())
        or (isinstance(node, ast.Suspend) and _holds_redacted(node.target, seen))
        or (isinstance(node, ast.Class) and _holds_redacted(node.shape.fields, seen))
    )


def _is_redacted(node: ast.AST) -> bool:
    representation = (node.annotations or {}).get("representation")
    if not isinstance(representation, dict):
        return False
    return cast("dict[str, object]", representation).get("id") == _REDACTED_ID


__all__ = ["redacted_keys"]
