"""How RPC messages are written (Effect's ``RpcSerialization``).

A serialization gives a ``Parser`` per connection: ``decode`` turns the
bytes or text received into messages, ``encode`` turns a message (or a
list of them) into what to send, ``None`` for nothing. ``codec_for`` gives
the codec of the values inside messages (payloads, chunks, exits).

- ``json``: one JSON value per frame (a batch is an array);
- ``ndjson`` / ``make_ndjson``: one JSON value per line, frames of any size;
- ``json_rpc`` / ``nd_json_rpc``: JSON-RPC 2.0, unframed or per line;
- ``make_schema_binary``: ``encoding.schema_binary`` frames. Envelopes are in
  fingerprint mode, values in the schema-evolving default mode.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol, Self, cast

from pyfect import schema as S
from pyfect._js import text_decoder, text_encode
from pyfect._json_text import parse, stringify
from pyfect._service_copy import replaced
from pyfect.context import Tag
from pyfect.encoding import schema_binary
from pyfect.encoding.schema_binary._parser import envelope_parser
from pyfect.encoding.schema_binary._passed_over import PassedOver
from pyfect.encoding.schema_binary._wire import is_frame_too_large
from pyfect.errors import TaggedError
from pyfect.layer import Layer
from pyfect.layer import succeed as layer_succeed
from pyfect.rpc._encoded_schema import EncodedSchema
from pyfect.rpc._json_rpc import (
    Batches,
    JsonRpcFrame,
    decode_json_rpc,
    encode_json_rpc,
    in_one_array,
)
from pyfect.rpc._received import TooLarge, Undecodable
from pyfect.rpc.message import RequestId, is_request_id

type CodecFor = Callable[[S.Top], S.Codec[Any, Any, Any, Any]]
"""The codec of a value schema in the messages: ``S.to_codec_json`` for
the text serializations."""

type Frame = bytes | str


class Parser(Protocol):
    """A connection's reader and writer of messages."""

    def decode(self, data: Frame, /) -> list[object]: ...
    def encode(self, response: object, /) -> Frame | None: ...


type OnDecodeError = Callable[[NdjsonDecodeError | MaxBufferSizeExceeded], None]
"""Receives what is wrong with each line or message a parser refuses, instead of ``decode``
raising."""


@dataclass(frozen=True, slots=True)
class _ParserOptions:
    on_decode_error: OnDecodeError | None = None
    """Receives refused lines and invalid JSON-RPC messages, instead of raising or skipping
    them."""
    in_place: bool = False
    """What a parser cannot read is a ``TooLarge`` or an ``Undecodable`` in its place among the
    messages where the format allows it, instead of raising."""


class _Framed:
    """The parser maker of a built-in format, which takes options. A plain call makes a parser
    that raises."""

    __slots__ = ("with_options",)

    def __init__(self, make: Callable[[_ParserOptions], Parser]) -> None:
        self.with_options = make

    def __call__(self) -> Parser:
        return self.with_options(_ParserOptions())


class RpcSerializationService:
    """A wire format of RPC messages (Effect's ``RpcSerialization``):
    ``make_unsafe`` makes a parser per connection and ``codec_for`` the
    codecs of the values inside messages."""

    __slots__ = (
        "_codec_for",
        "_make_unsafe",
        "content_type",
        "includes_framing",
        "supports_control_messages",
    )

    content_type: str
    """The HTTP content type of the frames."""
    includes_framing: bool
    """Whether a frame can hold part of a message (so a stream can be
    split anywhere)."""
    supports_control_messages: bool
    """Whether the peer understands Effect's RPC control messages (pings, acknowledgements,
    interrupts). Without them, socket clients send no pings and finish a discarded call once
    it is written; HTTP clients finish it on a 2xx status, not waiting for the body."""

    def __replace__(self, **changes: Any) -> Self:
        """A copy with ``changes`` to the constructor's arguments (``copy.replace``)."""
        return replaced(self, changes)

    def __init__(
        self,
        make_unsafe: Callable[[], Parser],
        content_type: str,
        includes_framing: bool,
        codec_for: CodecFor,
        supports_control_messages: bool = True,
    ) -> None:
        self._make_unsafe = make_unsafe
        self.supports_control_messages = supports_control_messages
        self.content_type = content_type
        self.includes_framing = includes_framing
        self._codec_for = codec_for

    def make_unsafe(self, *, on_decode_error: OnDecodeError | None = None) -> Parser:
        """A new parser, holding the state of one connection (a partly
        received frame, say). Its ``decode`` raises on malformed data, or
        ``MaxBufferSizeExceeded`` when a message is over a framed format's
        limit. With ``on_decode_error``, the NDJSON formats hand it each line
        that is not JSON, not UTF-8 or too long instead, so the lines around
        it still decode, and the JSON-RPC formats each value that is not a
        message (``JsonRpcDecodeError``); other formats and failures still raise."""
        return self._parser(_ParserOptions(on_decode_error))

    def _parser(self, options: _ParserOptions) -> Parser:
        make = self._make_unsafe
        return make.with_options(options) if isinstance(make, _Framed) else make()

    @property
    def codec_for(self) -> CodecFor:
        """``codec_for(schema)``: the codec of ``schema``'s values inside
        messages (``S.to_codec_json`` for the text formats). The same
        function for every serialization sharing it, since encode caches
        compare it by identity."""
        return self._codec_for


class RpcSerialization(Tag[RpcSerializationService], key="effect/rpc/RpcSerialization"):
    """The serialization of a client's or server's protocol."""


@dataclass(eq=False)
class MaxBufferSizeExceeded(TaggedError):
    """A message is over a size limit: an ndjson line read of more than ``max_buffer_size``
    bytes (characters, when it arrives as text), or a SchemaBinary frame read or written of more
    than ``max_frame_size`` bytes."""

    max_buffer_size: int

    @property
    def message(self) -> str:
        return f"RPC serialization buffer exceeded the maximum size of {self.max_buffer_size}"


@dataclass(eq=False)
class NdjsonDecodeError(TaggedError):
    """A line of an ndjson stream is not JSON, or not UTF-8."""

    cause: object


@dataclass(eq=False)
class JsonRpcDecodeError(NdjsonDecodeError):
    """A JSON value that is not a JSON-RPC message or batch, such as ``42``, ``{}`` or ``[]``
    (Effect's ``JsonRpcDecodeError``). A server answers it with ``-32600 Invalid Request``. A
    kind of ``NdjsonDecodeError`` so that an ``OnDecodeError`` receives it."""

    cause: object = None
    invalid_entries: int = 0
    """How many entries of a batch without requests are no messages: each is answered. In a batch
    with requests they are answered along with those, and are no error."""


type MaxBufferSize = int | Literal["unbounded"]

DEFAULT_MAX_BUFFER_SIZE = 16 * 1024 * 1024


def _codec_for_json(schema: S.Top) -> S.Codec[Any, Any, Any, Any]:
    return S.to_codec_json(schema)


def _text(data: Frame) -> str:
    return data if isinstance(data, str) else data.decode("utf-8", "replace")


class _JsonParser:
    __slots__ = ()

    def decode(self, data: Frame, /) -> list[object]:
        decoded = parse(_text(data))
        return list(decoded) if isinstance(decoded, list) else [decoded]

    def encode(self, response: object, /) -> Frame | None:
        return stringify(response)


json = RpcSerializationService(
    make_unsafe=_JsonParser,
    content_type="application/json",
    includes_framing=False,
    codec_for=_codec_for_json,
)
"""One JSON value per frame; a list of messages is one array."""


_BYTE_ORDER_MARK = "\ufeff"


class _NdjsonParser:
    """Lines of JSON across frames. The unfinished line is kept as pieces with its size, and each
    arriving frame is searched once, so a line trickled in small frames costs linear time
    (Effect's parser copies the line for every frame). Frames are split before they are decoded,
    as no multibyte character holds a newline byte, so invalid UTF-8 costs only its own line."""

    __slots__ = (
        "_decoder",
        "_in_place",
        "_max",
        "_on_decode_error",
        "_passing",
        "_pending",
        "_size",
    )

    def __init__(self, max_buffer_size: MaxBufferSize, options: _ParserOptions) -> None:
        self._max = max_buffer_size
        self._on_decode_error = options.on_decode_error
        self._in_place = options.in_place
        self._passing = False
        self._pending: list[str] = []
        self._size = 0
        self._decoder = text_decoder(fatal=True, ignore_bom=True)

    def decode(self, data: Frame, /) -> list[object]:
        return self._read(data, "\n") if isinstance(data, str) else self._read(data, b"\n")

    def _read[F: (bytes, str)](self, data: F, newline: F) -> list[object]:
        items: list[object] = []
        start = 0
        while start < len(data):
            end = data.find(newline, start)
            complete = end != -1
            if not complete:
                end = len(data)
            if self._passing:
                self._passing = not complete
            else:
                self._take(data[start:end], items, complete=complete)
            start = end + 1
        return items

    def _take(self, piece: Frame, items: list[object], *, complete: bool) -> None:
        self._size += len(piece)
        if isinstance(self._max, int) and self._size > self._max:
            self._too_large(piece, items, MaxBufferSizeExceeded(self._max), complete=complete)
            return
        try:
            text = self._text(piece, complete=complete)
        except UnicodeDecodeError as cause:
            self._give_up(complete=complete)
            self._report(NdjsonDecodeError(cause), cause)
            return
        if not complete:
            if text:
                self._pending.append(text)
            return
        line = "".join((*self._pending, text)) if self._pending else text
        self._pending = []
        self._size = 0
        self._parse(line, items)

    def _text(self, piece: Frame, *, complete: bool) -> str:
        if isinstance(piece, str):
            # Text cannot complete a character split across byte frames.
            return piece if self._size == len(piece) else self._decoder.decode(b"", True) + piece
        if complete and self._size == len(piece):
            return piece.decode().removeprefix(_BYTE_ORDER_MARK)
        text = self._decoder.decode(piece, complete)
        return text if self._pending else text.removeprefix(_BYTE_ORDER_MARK)

    def _parse(self, line: str, items: list[object]) -> None:
        line = line.removesuffix("\r")
        if not line:
            return
        try:
            items.append(parse(line))
        except ValueError as cause:
            if line.strip(" \t"):
                self._report(NdjsonDecodeError(cause), cause)

    def _too_large(
        self, piece: Frame, items: list[object], error: MaxBufferSizeExceeded, *, complete: bool
    ) -> None:
        """Only the request the line is for fails, when its start says which."""
        named = _named(self._start_of_line(piece), error) if self._in_place else None
        self._give_up(complete=complete)
        if named is None:
            self._report(error, None)
        else:
            items.append(named)

    def _start_of_line(self, piece: Frame) -> str:
        if not isinstance(piece, str):
            undecoded, _ = self._decoder.getstate()
            piece = (undecoded + piece).decode("utf-8", "replace")
        return "".join((*self._pending, piece))

    def _give_up(self, *, complete: bool) -> None:
        """Forgets the current line, and passes over the rest of it."""
        self._passing = not complete
        self._pending = []
        self._size = 0
        self._decoder.reset()

    def _report(
        self, error: NdjsonDecodeError | MaxBufferSizeExceeded, cause: Exception | None
    ) -> None:
        if self._on_decode_error is None:
            raise error from cause
        self._on_decode_error(error)

    def encode(self, response: object, /) -> Frame | None:
        if isinstance(response, list):
            messages = cast("list[object]", response)
            if not messages:
                return None
            return "".join(stringify(message) + "\n" for message in messages)
        return stringify(response) + "\n"


_NAMED = re.compile(
    r'\{"_tag":"(Request|Chunk|Exit)","(?:id|requestId)":("(?:[^"\\]|\\.){0,1024}+"|-?[0-9]{1,16}),'
)
"""How an encoded request, chunk or exit starts, as pyfect and Effect write it."""


def _named(line: str, error: MaxBufferSizeExceeded) -> TooLarge | None:
    found = _NAMED.match(line)
    if found is None:
        return None
    return TooLarge(found[1], cast("RequestId", parse(found[2])), error)


def make_ndjson(
    *, max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE
) -> RpcSerializationService:
    """One JSON value per line. A line longer than ``max_buffer_size``
    bytes, or characters when it arrives as text (16 MiB by default;
    ``"unbounded"`` for no limit) fails the decode with
    ``MaxBufferSizeExceeded`` (a client or server fails only the call the
    line is for, and reads on); a line that is not JSON or not UTF-8 with
    ``NdjsonDecodeError``. Either way the next line decodes. Blank lines
    are skipped."""
    return RpcSerializationService(
        make_unsafe=_Framed(lambda options: _NdjsonParser(max_buffer_size, options)),
        content_type="application/x-ndjson",
        includes_framing=True,
        codec_for=_codec_for_json,
    )


ndjson = make_ndjson()


class _JsonRpcMessages:
    """The messages in the JSON values of one connection, and the other way round."""

    __slots__ = ("_batches", "_control_messages", "_in_place", "_on_decode_error", "_strict")

    def __init__(self, control_messages: bool, strict: bool, options: _ParserOptions) -> None:
        self._batches: Batches = {}
        self._control_messages = control_messages
        self._strict = strict
        self._on_decode_error = options.on_decode_error
        self._in_place = options.in_place

    def read(self, value: object) -> list[object]:
        """Without a handler, a strict reader refuses what is no message, and another one skips
        what is no object."""
        refused: list[object] = []

        def refuse(invalid_entries: int) -> None:
            error = JsonRpcDecodeError(invalid_entries=invalid_entries)
            if self._on_decode_error is not None:
                self._on_decode_error(error)
            elif self._in_place:
                refused.append(Undecodable(error, is_last=False))
            else:
                raise error

        refuses = self._strict or self._on_decode_error is not None
        messages = decode_json_rpc(
            value,
            self._batches,
            control_messages=self._control_messages,
            strict=self._strict,
            refuse=refuse if refuses else None,
        )
        return refused + messages

    def write(self, response: object) -> list[JsonRpcFrame]:
        return encode_json_rpc(response, self._batches, strict=self._strict)


class _JsonRpcParser:
    __slots__ = ("_messages",)

    def __init__(self, messages: _JsonRpcMessages) -> None:
        self._messages = messages

    def decode(self, data: Frame, /) -> list[object]:
        return self._messages.read(parse(_text(data)))

    def encode(self, response: object, /) -> Frame | None:
        frames = self._messages.write(response)
        if not frames:
            return None
        return stringify(frames[0] if len(frames) == 1 else in_one_array(frames))


def json_rpc(
    *, content_type: str = "application/json", control_messages: bool = True, strict: bool = False
) -> RpcSerializationService:
    """JSON-RPC 2.0, one JSON value per frame: a request batch (an array)
    is answered with one array once each of its requests is done. Set
    ``control_messages=False`` so ``@effect/rpc/*`` methods are not read as RPC
    control messages.

    Set ``strict=True`` for plain JSON-RPC 2.0 peers (Effect's ``strict``): requests carry
    only ``jsonrpc``, ``id``, ``method`` and ``params`` (none for a ``None`` payload), a
    discarded call is a notification without an ``id``, a failure is its first typed error
    with an integer ``code`` and a string ``message`` (plus ``data``), else ``-32603 Internal
    error``, and control messages and stream chunks are not written (stream RPCs are not
    supported). Decoding ignores Effect's extensions: headers, trace fields, discard flags,
    chunks and encoded causes. It refuses a message without ``"jsonrpc": "2.0"`` or whose
    ``id`` is not a string or a number with ``JsonRpcDecodeError``."""
    return RpcSerializationService(
        make_unsafe=_Framed(
            lambda options: _JsonRpcParser(_JsonRpcMessages(control_messages, strict, options))
        ),
        content_type=content_type,
        includes_framing=False,
        codec_for=_codec_for_json,
        supports_control_messages=not strict,
    )


class _NdJsonRpcParser:
    __slots__ = ("_lines", "_messages")

    def __init__(self, lines: _NdjsonParser, messages: _JsonRpcMessages) -> None:
        self._lines = lines
        self._messages = messages

    def decode(self, data: Frame, /) -> list[object]:
        return [
            message for value in self._lines.decode(data) for message in self._messages.read(value)
        ]

    def encode(self, response: object, /) -> Frame | None:
        """Each batch response keeps to one line."""
        return self._lines.encode(self._messages.write(response))


def nd_json_rpc(
    *,
    content_type: str = "application/json-rpc",
    max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE,
    control_messages: bool = True,
    strict: bool = False,
) -> RpcSerializationService:
    """JSON-RPC 2.0, one JSON value per line (``control_messages`` and ``strict`` as in
    ``json_rpc``)."""
    return RpcSerializationService(
        make_unsafe=_Framed(
            lambda options: _NdJsonRpcParser(
                # Not in place: a JSON-RPC line over the limit does not start with its request's id.
                _NdjsonParser(max_buffer_size, replace(options, in_place=False)),
                _JsonRpcMessages(control_messages, strict, options),
            )
        ),
        content_type=content_type,
        includes_framing=True,
        codec_for=_codec_for_json,
        supports_control_messages=not strict,
    )


_SCHEMA_BINARY_MAX_FRAME_SIZE = 16 * 1024 * 1024
"""Effect's default ``max_frame_size`` for ``make_schema_binary``."""

type MaxFrameSize = int | Literal["unbounded"]


_REQUEST_ID_FIELDS = frozenset({"id", "requestId"})


class _SchemaBinaryParser:
    __slots__ = ("_in_place", "_max", "_reader", "_writer")

    def __init__(self, max_frame_size: int | None, options: _ParserOptions) -> None:
        self._max = max_frame_size
        self._in_place = options.in_place
        self._reader = envelope_parser(
            EncodedSchema, max_frame_size, _REQUEST_ID_FIELDS if options.in_place else None
        )
        self._writer = schema_binary.encoder(
            EncodedSchema, fingerprint=True, max_frame_size=max_frame_size
        )

    def decode(self, data: Frame, /) -> list[object]:
        chunk = text_encode(data) if isinstance(data, str) else data
        if self._in_place:
            return self._received(chunk)
        items = self._limited(lambda: self._reader.feed_sync(chunk))
        if self._reader.stashed is not None:
            # Raised now: the peer may send nothing more.
            self._limited(lambda: self._reader.feed_sync(b""))
        return items

    def _limited[A](self, run: Callable[[], A]) -> A:
        """A frame over the limit raises NDJSON's error, so that transports handle both alike."""
        try:
            return run()
        except S.SchemaError as error:
            if is_frame_too_large(error.issue):
                raise self._exceeded() from None
            raise

    def _received(self, chunk: bytes) -> list[object]:
        reader = self._reader
        try:
            items = reader.feed_sync(chunk)
        except S.SchemaError as error:
            return [self._undecodable(error)]
        for index, item in enumerate(items):
            if isinstance(item, PassedOver):
                items[index] = self._too_large(item)
        if reader.stashed is not None:
            # Not held for the next data: the peer may send nothing more.
            items.append(self._undecodable(reader.stashed))
        return items

    def _undecodable(self, error: S.SchemaError) -> Undecodable:
        """A failed parser reads nothing more. It fails while passing over a frame that is not a
        request's."""
        oversized = self._reader.passing is not None
        return Undecodable(self._exceeded() if oversized else error, is_last=True)

    def _too_large(self, frame: PassedOver) -> TooLarge | Undecodable:
        known = frame.known
        request_id = known.get("id", known.get("requestId"))
        if not is_request_id(request_id):
            return Undecodable(self._exceeded(), is_last=False)
        return TooLarge(str(known["_tag"]), request_id, self._exceeded())

    def _exceeded(self) -> MaxBufferSizeExceeded:
        return MaxBufferSizeExceeded(cast("int", self._max))

    def encode(self, response: object, /) -> Frame | None:
        if not isinstance(response, list):
            return self._limited(lambda: self._writer.encode(response))
        messages = cast("list[object]", response)
        return self._limited(lambda: self._writer.encode_many(messages)) if messages else None


def make_schema_binary(
    *,
    max_frame_size: MaxFrameSize = _SCHEMA_BINARY_MAX_FRAME_SIZE,
    fingerprint_payloads: bool = False,
    max_expanded_size: int | None = schema_binary.DEFAULT_MAX_EXPANDED_SIZE,
) -> RpcSerializationService:
    """``encoding.schema_binary`` over RPC, with Effect's wire format.
    ``max_frame_size`` limits a frame read or written: a larger one fails the call it is for with
    ``MaxBufferSizeExceeded``, and the connection goes on. ``max_expanded_size`` limits the
    values one payload's back-references name when its schema has checks
    (``schema_binary.to_codec``).
    Values are written in the default mode, whose schemas can evolve compatibly; with
    ``fingerprint_payloads`` they also carry their layout hash, and a peer with
    a different layout fails."""
    limit = None if max_frame_size == "unbounded" else max_frame_size

    def codec_for(schema: S.Top) -> S.Codec[Any, Any, Any, Any]:
        return schema_binary.to_codec_direct(
            cast("S.Codec[Any, Any, Any, Any]", schema),
            fingerprint=fingerprint_payloads,
            max_expanded_size=max_expanded_size,
        )

    return RpcSerializationService(
        make_unsafe=_Framed(lambda options: _SchemaBinaryParser(limit, options)),
        content_type="application/vnd.effect.rpc+schema-binary",
        includes_framing=True,
        codec_for=codec_for,
    )


def with_codec_for(
    service: RpcSerializationService, codec_for: CodecFor
) -> RpcSerializationService:
    """``service`` with other value codecs."""
    return service.__replace__(codec_for=codec_for)


layer_json: Layer[RpcSerialization] = layer_succeed(RpcSerialization, json)
"""``RpcSerialization`` as JSON (``json``)."""
layer_ndjson: Layer[RpcSerialization] = layer_succeed(RpcSerialization, ndjson)
"""``RpcSerialization`` as newline-delimited JSON (``ndjson``)."""


def layer_ndjson_with(
    *, max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE
) -> Layer[RpcSerialization]:
    return layer_succeed(RpcSerialization, make_ndjson(max_buffer_size=max_buffer_size))


def layer_schema_binary(
    *,
    max_frame_size: MaxFrameSize = _SCHEMA_BINARY_MAX_FRAME_SIZE,
    fingerprint_payloads: bool = False,
) -> Layer[RpcSerialization]:
    return layer_succeed(
        RpcSerialization,
        make_schema_binary(
            max_frame_size=max_frame_size, fingerprint_payloads=fingerprint_payloads
        ),
    )


def layer_json_rpc(
    *, content_type: str = "application/json", control_messages: bool = True, strict: bool = False
) -> Layer[RpcSerialization]:
    return layer_succeed(
        RpcSerialization,
        json_rpc(content_type=content_type, control_messages=control_messages, strict=strict),
    )


def layer_nd_json_rpc(
    *,
    content_type: str = "application/json-rpc",
    max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE,
    control_messages: bool = True,
    strict: bool = False,
) -> Layer[RpcSerialization]:
    return layer_succeed(
        RpcSerialization,
        nd_json_rpc(
            content_type=content_type,
            max_buffer_size=max_buffer_size,
            control_messages=control_messages,
            strict=strict,
        ),
    )


def is_binary(service: RpcSerializationService) -> bool:
    """Whether the serialization writes bytes rather than text."""
    return "json" not in service.content_type


def encode_text(frame: Frame) -> bytes:
    return frame if isinstance(frame, bytes) else text_encode(frame)


__all__ = [
    "DEFAULT_MAX_BUFFER_SIZE",
    "CodecFor",
    "Frame",
    "JsonRpcDecodeError",
    "MaxBufferSize",
    "MaxBufferSizeExceeded",
    "MaxFrameSize",
    "NdjsonDecodeError",
    "OnDecodeError",
    "Parser",
    "RpcSerialization",
    "RpcSerializationService",
    "encode_text",
    "is_binary",
    "json",
    "json_rpc",
    "layer_json",
    "layer_json_rpc",
    "layer_nd_json_rpc",
    "layer_ndjson",
    "layer_ndjson_with",
    "layer_schema_binary",
    "make_ndjson",
    "make_schema_binary",
    "nd_json_rpc",
    "ndjson",
    "with_codec_for",
]
