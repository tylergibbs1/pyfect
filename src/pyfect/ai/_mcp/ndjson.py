"""The lines of an MCP peer's NDJSON over stdio, framed as Effect frames them
(``McpClient.ts`` ``stdio``, and ``RpcSerialization.ndjson`` under
``McpServer.layerStdio``): a line ends at ``\\n``, without a ``\\r`` before it.
Text after the last ``\\n`` when the input ends is no message and is dropped,
where ``split_lines`` would give it as a last line."""

from __future__ import annotations

from collections.abc import Sequence

from pyfect.channel import LineTooLongError
from pyfect.stream import Stream


class _Pending:
    """The text of a line not ended yet, in pieces joined once it ends, or ``None`` once it is
    too long."""

    __slots__ = ("length", "pieces")

    def __init__(self) -> None:
        self.pieces: list[str] | None = []
        self.length = 0

    def add(self, piece: str) -> None:
        if self.pieces is not None:
            self.pieces.append(piece)
            self.length += len(piece)

    def end(self) -> str | None:
        """The line, now that it has ended."""
        line = None if self.pieces is None else "".join(self.pieces).removesuffix("\r")
        self.pieces = []
        self.length = 0
        return line


def ndjson_lines[E, R](
    text: Stream[str, E, R], max_length: int
) -> Stream[str | LineTooLongError, E, R]:
    """The lines of ``text``, with a ``LineTooLongError`` in the place of a line longer than
    ``max_length`` characters. It comes as soon as that much of the line has arrived, and the
    rest is passed over."""

    def split(pending: _Pending, chunk: str) -> tuple[_Pending, Sequence[str | LineTooLongError]]:
        lines: list[str | LineTooLongError] = []
        *ended, rest = chunk.split("\n")
        for piece in ended:
            pending.add(piece)
            line = pending.end()
            if line is not None:
                lines.append(line if len(line) <= max_length else LineTooLongError(max_length))
        pending.add(rest)
        if pending.length > max_length:
            pending.pieces = None
            pending.length = 0
            lines.append(LineTooLongError(max_length))
        return pending, lines

    return text.map_accum(_Pending, split)
