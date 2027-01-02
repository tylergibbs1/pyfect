"""The defects a side of a connection writes itself."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from pyfect import exit as Exit
from pyfect import schema as S
from pyfect._core import Effect
from pyfect.rpc._received import TooLarge
from pyfect.rpc.serialization import CodecFor, JsonRpcDecodeError

type EncodeExit = Callable[[object], Effect[Any, S.SchemaError, Any]]


def encode_defect_for(codec_for: CodecFor) -> Callable[[object], object]:
    """How a protocol writes a defect it hit itself."""
    encode = S.encode_sync(codec_for(S.Defect()))

    def encode_defect(error: object) -> object:
        encoded: object = encode(error)
        if isinstance(error, JsonRpcDecodeError) and isinstance(encoded, dict):
            # Where the JSON-RPC encoder reads it, as in Effect.
            cause = {"invalidEntries": error.invalid_entries}
            return {**cast("dict[str, object]", encoded), "cause": cause}
        return encoded

    return encode_defect


def encode_died_for(codec_for: CodecFor) -> EncodeExit:
    """How the exit of a call that can only have died is written."""
    return S.encode_unknown_effect(codec_for(S.Exit(S.Never, S.Never, S.Defect())))


def refusal_for(codec_for: CodecFor) -> Callable[[TooLarge], Effect[dict[str, Any]]]:
    """The answer to a request too large to read or write, which the server never sees: a
    defect, as for a payload that does not decode."""
    encode_exit = encode_died_for(codec_for)

    def refusal(request: TooLarge) -> Effect[dict[str, Any]]:
        encoded: Effect[Any, S.SchemaError] = encode_exit(Exit.die(request.error))
        return encoded.or_die().map(
            lambda exit: {"_tag": "Exit", "requestId": request.request_id, "exit": exit}
        )

    return refusal


__all__ = ["EncodeExit", "encode_defect_for", "encode_died_for", "refusal_for"]
