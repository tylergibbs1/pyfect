"""A stateful parser of concatenated SchemaBinary frames."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pyfect._core import Effect
from pyfect._primitives import _FailCause, _Succeed, _Suspend  # pyright: ignore[reportPrivateUsage]
from pyfect.cause import fail as fail_cause
from pyfect.encoding.schema_binary import _dictionary as D
from pyfect.encoding.schema_binary import _wire as W
from pyfect.encoding.schema_binary._decode import decode_frame_body
from pyfect.encoding.schema_binary._fingerprint import Mode, compile_mode
from pyfect.encoding.schema_binary._layout import Layout
from pyfect.encoding.schema_binary._passed_over import Passing, Unnamed
from pyfect.encoding.schema_binary._reader import Reader
from pyfect.encoding.schema_binary._target import compile_target
from pyfect.schema import Codec, ParseOptions, SchemaError


class Parser[T](Protocol):
    """Values from a stream of chunks holding concatenated frames.

    Values completed before a failure remain observable: the failure is
    raised by the next call. After a failure, the parser rejects further
    calls."""

    def feed_sync(self, chunk: bytes, /) -> list[T]:
        """Feeds a chunk and returns the values it completed."""
        ...

    def end_sync(self) -> None:
        """Finishes; raises ``SchemaError`` for an incomplete frame."""
        ...

    def feed(self, chunk: bytes, /) -> Effect[list[T], SchemaError]:
        """``feed_sync`` as an effect."""
        ...

    @property
    def end(self) -> Effect[None, SchemaError]:
        """``end_sync`` as an effect."""
        ...


def _effect_of[A](f: Callable[[], A]) -> Effect[A, SchemaError]:
    def run() -> Effect[A, SchemaError]:
        try:
            return _Succeed(f())
        except SchemaError as error:
            return _FailCause(fail_cause(error))

    return _Suspend(run)


@dataclass(slots=True, eq=False)
class FrameParser[T]:
    """``decode_encoded`` runs the target schema pass on each framed value;
    ``None`` yields the raw binary-decoded values."""

    layout: Layout
    mode: Mode
    options: ParseOptions
    max_frame_size: int | None
    decode_encoded: Callable[[object], object] | None
    dict_: D.DictRead | None
    max_expanded_size: int | None = None
    names: frozenset[str] | None = None
    """The fields that name what a frame is for. With them, a frame over ``max_frame_size`` is
    passed over, a ``PassedOver`` in its place, and fails the parser only if it has no name."""
    passing: Passing | None = None
    buffer: bytearray = field(default_factory=bytearray)
    needed: int = 0
    """The buffered bytes the next frame needs, once its header is read: chunks are only
    appended until then, so a frame trickled in small chunks costs linear time."""
    stashed: SchemaError | None = None
    spent: bool = False

    def _error(self, expected: str, input: object = W.NO_INPUT) -> SchemaError:
        return SchemaError(W.invalid_value(expected, input, self.options))

    def _take_stashed(self) -> None:
        if self.stashed is not None:
            error = self.stashed
            self.stashed = None
            raise error
        if self.spent:
            raise self._error("parser is spent")

    def _fail(self, error: SchemaError, out: list[T]) -> list[T]:
        self.spent = True
        self.buffer = bytearray()
        if not out:
            raise error
        self.stashed = error
        return out

    def _frame_header(self, buf: bytes, pos: int) -> tuple[int, int] | None:
        """The frame length and the header's: ``None`` until it is whole."""
        buffered = len(buf) - pos
        value = 0
        for i in range(min(10, buffered)):
            b = buf[pos + i]
            value |= (b & 0x7F) << (7 * i)
            if b < 0x80:
                if value > W.MAX_SAFE:
                    raise self._error("safe integer length", value)
                if value == 0:
                    raise self._error("nonzero frame length", value)
                return value, i + 1
        if buffered >= 10:
            raise self._error("uvarint", buf[pos : pos + 10])
        return None

    def _whole(self, chunk: bytes) -> bytes | None:
        """The buffered bytes with ``chunk``, or ``None`` while the next frame is still short
        of them (``chunk`` is then only appended)."""
        if not self.buffer:
            return bytes(chunk)
        self.buffer += chunk
        if len(self.buffer) < self.needed:
            return None
        return bytes(self.buffer)

    def feed_sync(self, chunk: bytes, /) -> list[T]:
        self._take_stashed()
        buf = self._whole(chunk)
        out: list[T] = []
        if buf is not None:
            try:
                self._read_frames(buf, out)
            except SchemaError as error:
                return self._fail(error, out)
        return out

    def _read_frames(self, buf: bytes, out: list[T]) -> None:
        """The frames whole in ``buf`` join ``out``; the rest is buffered."""
        self.needed = 0
        pos = 0
        while True:
            if self.passing is not None:
                pos = self._pass(self.passing, buf, pos, out)
                if self.passing.left:
                    break
                self.passing = None
            header = self._frame_header(buf, pos)
            if header is None:
                break
            length, header_length = header
            if self.max_frame_size is not None and length > self.max_frame_size:
                if self.names is None:
                    raise SchemaError(W.frame_too_large(length, self.options))
                self.passing = Passing(self.layout, self.mode, self.names, length)
                pos += header_length
                continue
            if header_length + length > len(buf) - pos:
                self.needed = header_length + length
                break
            start = pos + header_length
            reader = Reader(
                buf,
                start,
                start + length,
                self.options,
                self.mode.positional,
                self.dict_,
                self.mode.reject_unknown_fields,
                expansion=self.max_expanded_size,
            )
            try:
                value = decode_frame_body(self.layout, reader, self.mode)
            except W.IssueError as error:
                raise SchemaError(error.issue) from None
            decode = self.decode_encoded
            out.append(value if decode is None else decode(value))  # pyright: ignore[reportArgumentType]
            pos = start + length
        self.buffer = bytearray(buf[pos:])

    def _pass(self, passing: Passing, buf: bytes, pos: int, out: list[T]) -> int:
        """Where the frame passed over ends in ``buf``. It stays ``passing`` when it fails."""
        try:
            pos, found = passing.feed(buf, pos)
        except Unnamed:
            raise SchemaError(W.frame_too_large(W.NO_INPUT, self.options)) from None
        if found is not None:
            out.append(found)  # pyright: ignore[reportArgumentType]
        return pos

    def end_sync(self) -> None:
        self._take_stashed()
        self.spent = True
        rest = bytes(self.buffer)
        self.buffer = bytearray()
        if rest or self.passing is not None:
            raise self._error("complete value", rest)

    def feed(self, chunk: bytes, /) -> Effect[list[T], SchemaError]:
        return _effect_of(lambda: self.feed_sync(chunk))

    @property
    def end(self) -> Effect[None, SchemaError]:
        return _effect_of(self.end_sync)


def make_parser(  # noqa: PLR0917
    layout: Layout,
    mode: Mode,
    options: ParseOptions,
    max_frame_size: int | None,
    decode_encoded: Callable[[object], Any] | None,
    dictionary: bool,
    max_expanded_size: int | None = None,
) -> FrameParser[Any]:
    return FrameParser(
        layout,
        mode,
        options,
        max_frame_size,
        decode_encoded,
        {} if dictionary else None,
        max_expanded_size,
    )


def envelope_parser(
    schema: Codec[Any, Any, Any, Any], max_frame_size: int | None, names: frozenset[str] | None
) -> FrameParser[Any]:
    """A fingerprint-mode parser of a schema the binary layer validates on its own, with
    ``FrameParser.names``."""
    layout = compile_target(schema).layout
    mode = compile_mode(layout, fingerprint=True)
    return FrameParser(layout, mode, {}, max_frame_size, None, None, names=names)
