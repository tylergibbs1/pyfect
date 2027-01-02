"""RPC messages as JSON-RPC 2.0 (the framing-free half of Effect's
``RpcSerialization.jsonRpc``).

A request batch (an array) is answered by one array once each of its
requests has its exit; ``Batches`` tracks them per connection.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from pyfect._json_text import stringify
from pyfect._peer_keys import peer_key
from pyfect.rpc.message import RequestId, is_request_id

EFFECT_METHOD = "@effect/rpc/"
JSON_RPC_INTERNAL_ERROR = -32603
_CONTROL_TAGS = frozenset({"Ping", "Pong", "Interrupt", "Ack", "Eof"})

type Message = dict[str, Any]


@dataclass(slots=True, eq=False)
class _Batch:
    size: int = 0
    invalid_entries: int = 0
    responses: dict[object, Mapping[str, Any]] = field(
        default_factory=dict[object, Mapping[str, Any]]
    )


type Batches = dict[object, _Batch]
type JsonRpcFrame = Message | list[Message]
"""A message, or the response to a batch."""


def _key(request_id: RequestId) -> object:
    """A request id as a dict key: ``1`` and ``"1"`` stay apart, as in a JS
    ``Map``, and a peer cannot choose its hash (``peer_key``)."""
    return (type(request_id), peer_key(request_id))


def _mapping(value: object) -> Mapping[str, Any] | None:
    return cast("Mapping[str, Any]", value) if isinstance(value, Mapping) else None


# --- decoding --------------------------------------------------------------------------


def decode_json_rpc(
    decoded: object,
    batches: Batches,
    *,
    control_messages: bool = True,
    strict: bool = False,
    refuse: Callable[[int], None] | None = None,
) -> list[object]:
    """The messages of a parsed JSON-RPC value. Without ``control_messages``, an
    ``@effect/rpc/*`` method is an ordinary notification, for plain JSON-RPC peers; ``strict``
    also ignores Effect's extensions (headers, trace fields, discard, chunks, causes).

    With ``refuse``, a value that is not a message (a non-object, an object with none of
    ``method``, ``result`` or ``error``, an empty batch) is refused; without, every object is
    read as a message and other values are skipped. ``strict`` also takes only ``"jsonrpc":
    "2.0"`` and ids that are strings or numbers. Invalid entries of a batch are answered with
    its requests; ``refuse`` is told how many there are when it has none."""
    is_message = (
        _is_strict_message if strict else _is_object if refuse is None else _is_json_rpc_message
    )
    if isinstance(decoded, list):
        items = cast("list[object]", decoded)
        batch = _Batch()
        messages: list[object] = []
        for item in items:
            if not is_message(item):
                if refuse is not None:
                    batch.invalid_entries += 1
                continue
            message = _decode_message(cast("Mapping[str, Any]", item), control_messages, strict)
            messages.append(message)
            request_id = message.get("id")
            # A request with an invalid id is answered by a defect, not an exit.
            if (
                message["_tag"] == "Request"
                and not message.get("isNotification")
                and is_request_id(request_id)
            ):
                batch.size += 1
                batches[_key(request_id)] = batch
        if refuse is not None and (not items or (batch.invalid_entries and not batch.size)):
            refuse(batch.invalid_entries)
        return messages
    if is_message(decoded):
        return [_decode_message(cast("Mapping[str, Any]", decoded), control_messages, strict)]
    if refuse is not None:
        refuse(0)
    return []


def _is_object(value: object) -> bool:
    return isinstance(value, Mapping)


def _is_json_rpc_message(value: object) -> bool:
    return isinstance(value, Mapping) and any(key in value for key in ("method", "result", "error"))


def _is_strict_message(value: object) -> bool:
    if not _is_json_rpc_message(value):
        return False
    message = cast("Mapping[str, object]", value)
    request_id = message.get("id")
    return message.get("jsonrpc") == "2.0" and (request_id is None or is_request_id(request_id))


def _decode_message(decoded: Mapping[str, Any], control_messages: bool, strict: bool) -> Message:
    if "method" in decoded:
        return _decode_request(decoded, control_messages and not strict, strict)
    return _decode_response(decoded, strict)


def _decode_request(request: Mapping[str, Any], control_messages: bool, strict: bool) -> Message:
    method = request["method"]
    request_id = request.get("id")
    if (
        control_messages
        and request_id is None
        and isinstance(method, str)
        and method.startswith(EFFECT_METHOD)
    ):
        tag = method[len(EFFECT_METHOD) :]
        params = _mapping(request.get("params"))
        if params is not None and "requestId" in params:
            return {"_tag": tag, "requestId": params["requestId"]}
        return {"_tag": tag}
    params = request.get("params")
    headers = request.get("headers")
    message: Message = {
        "_tag": "Request",
        "id": "" if request_id is None else request_id,
        "tag": method,
        "payload": params,
        "headers": [] if strict or headers is None else headers,
    }
    if "id" not in request:
        message["isNotification"] = True
    if strict:
        return message
    if request.get("discard") is True:
        message["discard"] = True
    if request.get("spanId"):
        message["traceId"] = request.get("traceId")
        message["spanId"] = request["spanId"]
        message["sampled"] = request.get("sampled")
    return message


def _decode_response(response: Mapping[str, Any], strict: bool) -> Message:
    response_id = response.get("id")
    request_id = "" if response_id is None else response_id
    error = _mapping(response.get("error")) if "error" in response else None
    if not strict:
        if error is not None and error.get("_tag") == "Defect":
            return {"_tag": "Defect", "defect": error.get("data")}
        if response.get("chunk") is True:
            return {"_tag": "Chunk", "requestId": request_id, "values": response.get("result")}
    if error is None:
        exit: Message = {"_tag": "Success", "value": response.get("result")}
    elif not strict and error.get("_tag") == "Cause":
        exit = {"_tag": "Failure", "cause": error.get("data")}
    else:
        exit = {"_tag": "Failure", "cause": [{"_tag": "Fail", "error": error}]}
    return {"_tag": "Exit", "requestId": request_id, "exit": exit}


# --- encoding --------------------------------------------------------------------------


def encode_json_rpc(
    response: object, batches: Batches, *, strict: bool = False
) -> list[JsonRpcFrame]:
    """The JSON-RPC values of a message or a list of them; none while a batch waits for more
    of its exits, or when nothing is written. ``strict`` writes plain JSON-RPC 2.0 (Effect's
    ``strict``): requests without Effect's extensions, a discarded call as a notification, a
    failure as its first typed error with an integer ``code`` and a string ``message`` (else
    ``-32603 Internal error``), and no control messages or stream chunks."""
    responses = cast(
        "list[Mapping[str, Any]]", response if isinstance(response, list) else [response]
    )
    encoded = (_encode_raw(each, batches, strict) for each in responses)
    return [frame for frame in encoded if frame is not None]


def in_one_array(frames: Sequence[JsonRpcFrame]) -> list[Message]:
    return [m for frame in frames for m in (frame if isinstance(frame, list) else [frame])]


def _encode_raw(response: Mapping[str, Any], batches: Batches, strict: bool) -> JsonRpcFrame | None:
    # Only exits complete a batch: chunks and control messages go out at once.
    if response["_tag"] == "Defect":
        invalid_entries = _invalid_entries(response.get("defect"))
        if invalid_entries:
            return _invalid_requests(invalid_entries)
    if response["_tag"] != "Exit":
        return _encode_message(response, strict)
    request_id = response.get("requestId")
    if not is_request_id(request_id):
        return _encode_exit(response, strict)
    key = _key(request_id)
    batch = batches.pop(key, None)
    if batch is None:
        return _encode_exit(response, strict)
    batch.responses[key] = response
    if batch.size == len(batch.responses):
        answers = [_encode_exit(r, strict) for r in batch.responses.values()]
        return answers + _invalid_requests(batch.invalid_entries)
    return None


_INTERNAL_ERROR: Message = {"code": JSON_RPC_INTERNAL_ERROR, "message": "Internal error"}
_PARSE_ERROR: Message = {"code": -32700, "message": "Parse error"}
_INVALID_REQUEST: Message = {"code": -32600, "message": "Invalid Request"}
_DECODE_ERRORS: dict[object, Message] = {
    "NdjsonDecodeError": _PARSE_ERROR,
    "JsonRpcDecodeError": _INVALID_REQUEST,
}
# Effect's own clients are sent the defect of a line over the limit.
_STRICT_DECODE_ERRORS = {**_DECODE_ERRORS, "MaxBufferSizeExceeded": _PARSE_ERROR}


def _invalid_requests(count: int) -> list[Message]:
    return [{"jsonrpc": "2.0", "id": None, "error": dict(_INVALID_REQUEST)} for _ in range(count)]


def _invalid_entries(defect: object) -> int:
    """The count an encoded ``JsonRpcDecodeError`` holds."""
    encoded = _mapping(defect)
    if encoded is None or encoded.get("name") != "JsonRpcDecodeError":
        return 0
    cause = _mapping(encoded.get("cause"))
    count = None if cause is None else cause.get("invalidEntries")
    return count if isinstance(count, int) else 0


def _encode_message(response: Mapping[str, Any], strict: bool) -> Message | None:
    tag = response["_tag"]
    if tag == "Request":
        return _encode_request(response, strict)
    if tag == "Exit":
        return _encode_exit(response, strict)
    if strict and (tag in _CONTROL_TAGS or tag == "Chunk"):
        return None
    if tag in _CONTROL_TAGS:
        message: Message = {"jsonrpc": "2.0", "method": EFFECT_METHOD + tag}
        if "requestId" in response:
            message["params"] = {"requestId": response["requestId"]}
        return message
    if tag == "Chunk":
        return {
            "jsonrpc": "2.0",
            "chunk": True,
            "id": response["requestId"],
            "result": response["values"],
        }
    return _encode_defect(response.get("defect"), strict)


def _encode_defect(encoded: object, strict: bool) -> Message:
    defect = _mapping(encoded)
    decode_errors = _STRICT_DECODE_ERRORS if strict else _DECODE_ERRORS
    decode_error = None if defect is None else decode_errors.get(defect.get("name"))
    if decode_error is not None:
        error = dict(decode_error)
    elif strict:
        error = dict(_INTERNAL_ERROR)
    else:
        error = {"_tag": "Defect", **_INTERNAL_ERROR, "data": encoded}
    return {"jsonrpc": "2.0", "id": None, "error": error}


def _encode_request(request: Mapping[str, Any], strict: bool) -> Message:
    if strict:
        strict_message: Message = {"jsonrpc": "2.0", "method": request["tag"]}
        if request.get("payload") is not None:
            strict_message["params"] = request["payload"]
        if not (request.get("isNotification") or request.get("discard")):
            strict_message["id"] = request["id"]
        return strict_message
    message: Message = {
        "jsonrpc": "2.0",
        "method": request["tag"],
        "params": request.get("payload"),
    }
    if not request.get("isNotification"):
        message["id"] = request["id"]
    if request.get("headers"):
        message["headers"] = request["headers"]
    if request.get("discard"):
        message["discard"] = True
    for key in ("traceId", "spanId", "sampled"):
        if request.get(key) is not None:
            message[key] = request[key]
    return message


def _encode_exit(response: Mapping[str, Any], strict: bool) -> Message:
    exit = cast("Mapping[str, Any]", response["exit"])
    message: Message = {"jsonrpc": "2.0"}
    if response.get("requestId") is not None:
        message["id"] = response["requestId"]
    if exit["_tag"] == "Success":
        message["result"] = exit.get("value")
        return message
    cause = cast("Sequence[Mapping[str, Any]]", exit["cause"])
    if strict:
        message["error"] = _strict_error(cause)
        return message
    failure = next((f for f in cause if f.get("_tag") == "Fail"), None)
    error = None if failure is None else _mapping(failure.get("error"))
    message["error"] = {
        "_tag": "Cause",
        "code": 0 if error is None or "code" not in error else _number(error["code"]),
        "message": error["message"]
        if error is not None and "message" in error
        else stringify(cause),
        "data": cause,
    }
    return message


def _strict_error(cause: Sequence[Mapping[str, Any]]) -> Message:
    """The first typed error with an integer ``code`` and a string ``message``, with its
    ``data``; else ``-32603 Internal error``."""
    for failure in cause:
        if failure.get("_tag") != "Fail":
            continue
        error = _mapping(failure.get("error"))
        if error is None:
            continue
        code = error.get("code")
        text = error.get("message")
        if _is_integer(code) and isinstance(text, str):
            out: Message = {"code": code, "message": text}
            if "data" in error:
                out["data"] = error["data"]
            return out
    return dict(_INTERNAL_ERROR)


def _is_integer(value: object) -> bool:
    """JS ``Number.isInteger``."""
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def _number(value: object) -> int | float | None:
    """JS ``Number(value)`` as JSON writes it: ``None`` for ``NaN``."""
    if isinstance(value, (bool, int)):
        return int(value)
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if value is None:
        return 0
    try:
        number = float(value.strip() or "0") if isinstance(value, str) else math.nan
    except ValueError:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return int(number) if number.is_integer() else number


__all__ = [
    "EFFECT_METHOD",
    "JSON_RPC_INTERNAL_ERROR",
    "Batches",
    "JsonRpcFrame",
    "decode_json_rpc",
    "encode_json_rpc",
    "in_one_array",
]
