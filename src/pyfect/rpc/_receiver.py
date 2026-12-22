"""How the RPC transports read a connection."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc.serialization import (
    Frame,
    MaxBufferSizeExceeded,
    OnDecodeError,
    RpcSerializationService,
    _ParserOptions,
)


class Receiver:
    """The parser of one connection, as the transports use it: ``receive`` never raises. What
    could not be read comes in its place among the messages, so what came before it is still
    read and every transport has to say what it does about it."""

    __slots__ = ("_parser",)

    def __init__(
        self,
        serialization: RpcSerializationService,
        *,
        on_decode_error: OnDecodeError | None = None,
    ) -> None:
        options = _ParserOptions(on_decode_error, in_place=True)
        self._parser = serialization._parser(options)

    def encode(self, message: object) -> Frame | None:
        return self._parser.encode(message)

    def receive(self, data: Frame) -> list[object | TooLarge | Undecodable]:
        try:
            return self._parser.decode(data)
        except Exception as error:
            return [Undecodable(error, is_last=isinstance(error, MaxBufferSizeExceeded))]


__all__ = ["Receiver"]
