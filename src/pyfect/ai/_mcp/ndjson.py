"""The lines of an MCP peer's NDJSON over stdio, framed as Effect frames them
(``McpClient.ts`` ``stdio``, and ``RpcSerialization.ndjson`` under
``McpServer.layerStdio``): a line ends at ``\\n``, without a ``\\r`` before it.
What follows the last ``\\n`` when the input ends is no message and is dropped,
where ``split_lines`` would give it as a last line."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from pyfect.channel import LineTooLongError
from pyfect.rpc.serialization import MaxBufferSize
from pyfect.stream import Stream


class _Pending:
    """A line not ended yet, in pieces joined once it ends, or ``None`` once it is too long."""

    __slots__ = ("length", "pieces")

    def __init__(self) -> None:
        self.pieces: list[bytes] | None = []
        self.length = 0

    def add(self, piece: bytes) -> None:
        if self.pieces is not None:
            self.pieces.append(piece)
            self.length += len(piece)

    def end(self) -> bytes | None:
        """The line, now that it has ended."""
        line = None if self.pieces is None else b"".join(self.pieces).removesuffix(b"\r")
        self.pieces = []
        self.length = 0
        return line


def ndjson_lines[E, R](
    data: Stream[bytes, E, R], max_bytes: MaxBufferSize
) -> Stream[bytes | LineTooLongError, E, R]:
    """The lines of ``data``, with a ``LineTooLongError`` in the place of a line of more than
    ``max_bytes``. It comes as soon as that much of the line has arrived, and the rest is passed
    over. Each line is left to be decoded on its own (``decoded``), so bytes that are not UTF-8
    cost no other line: no character of several bytes holds a newline byte."""
    too_long = LineTooLongError(0 if max_bytes == "unbounded" else max_bytes)
    limit = math.inf if max_bytes == "unbounded" else max_bytes

    def split(
        pending: _Pending, chunk: bytes
    ) -> tuple[_Pending, Sequence[bytes | LineTooLongError]]:
        lines: list[bytes | LineTooLongError] = []
        *ended, rest = chunk.split(b"\n")
        for piece in ended:
            pending.add(piece)
            line = pending.end()
            if line is not None:
                lines.append(line if len(line) <= limit else too_long)
        pending.add(rest)
        if pending.length > limit:
            pending.pieces = None
            pending.length = 0
            lines.append(too_long)
        return pending, lines

    return data.map_accum(_Pending, split)


def decoded(line: bytes, errors: Literal["strict", "replace"]) -> str:
    """The text of ``line``, without a byte order mark. With ``"strict"``, bytes that are not
    UTF-8 raise a ``UnicodeDecodeError``, which is a ``ValueError``."""
    return line.decode("utf-8", errors).removeprefix("\ufeff")
