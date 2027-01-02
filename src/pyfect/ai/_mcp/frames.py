"""JSON-RPC messages as the transports write and read them: JSON text.

stdio, HTTP event streams and ``mcp_test`` all go through ``write`` and
``read``, so a message reaches the other side as JSON values (lists, not
tuples; ``1`` for ``1.0``) whichever transport carries it."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, NewType, cast

from pyfect import _json_text
from pyfect.ai.mcp_schema import RequestId, parse_request_id

Frame = NewType("Frame", str)
"""One message written as JSON text."""


def write(message: object) -> Frame:
    """``message`` as JSON text, written as JavaScript writes it."""
    return Frame(_json_text.stringify(message))


_MAX_SAFE_INTEGER = 2**53 - 1


def id_to_answer(value: object) -> RequestId | None:
    """``value`` as the id of a request to serve (Effect's ``isRequestId``): a string, or a
    whole number that a peer counting in floats holds exactly, else ``None``."""
    id = parse_request_id(value)
    if id is None or isinstance(id, str):
        return id
    return id if abs(id) <= _MAX_SAFE_INTEGER and float(id).is_integer() else None


def read(frame: str) -> _json_text.Json:
    """The message, or the batch of them, that ``frame`` holds; ``ValueError`` when it is not
    JSON. An ``id`` that a float rounds to a whole number the peer did not write is ``None``: it
    is no id to answer with."""
    parsed = _json_text.parse(frame)
    if any(_is_whole_float(m.get("id")) for m in _messages(parsed)):
        marked = _json_text.parse(frame, parse_float=_marking_rounded)
        for message, marks in zip(_messages(parsed), _messages(marked), strict=True):
            if isinstance(marks.get("id"), _Rounded):
                message["id"] = None
    return parsed


class _Rounded(float):
    """A whole number read from the text of another number."""

    __slots__ = ()


def _messages(parsed: _json_text.Json) -> list[dict[str, Any]]:
    items = cast("list[Any]", parsed if isinstance(parsed, list) else [parsed])
    return [item for item in items if isinstance(item, dict)]


def _is_whole_float(value: object) -> bool:
    return isinstance(value, float) and value.is_integer()


def _marking_rounded(text: str) -> float:
    value = float(text)
    if not value.is_integer() or abs(value) > _MAX_SAFE_INTEGER:
        return value  # no id to answer, rounded or not
    if value == 0:  # an exponent can be too small for a Decimal
        return _Rounded(value) if text.lower().partition("e")[0].strip("-.0") else value
    return value if Decimal(text) == value else _Rounded(value)
