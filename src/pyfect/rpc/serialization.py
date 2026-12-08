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

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, Self, cast

from pyfect import schema as S
from pyfect._js import text_decoder, text_encode
from pyfect._json_text import parse, stringify
from pyfect._service_copy import replaced
from pyfect.context import Tag
from pyfect.encoding import schema_binary
from pyfect.errors import TaggedError
from pyfect.layer import Layer
from pyfect.layer import succeed as layer_succeed
from pyfect.rpc._encoded_schema import EncodedSchema
from pyfect.rpc._json_rpc import Batches, decode_json_rpc, encode_json_rpc

type CodecFor = Callable[[S.Top], S.Codec[Any, Any, Any, Any]]
"""The codec of a value schema in the messages: ``S.to_codec_json`` for
the text serializations."""

type Frame = bytes | str


class Parser(Protocol):
    """A connection's reader and writer of messages."""

    def decode(self, data: Frame, /) -> list[object]: ...
    def encode(self, response: object, /) -> Frame | None: ...


type OnDecodeError = Callable[[NdjsonDecodeError], None]
"""Receives each malformed NDJSON line instead of ``decode`` raising."""


class _Framed:
    """The parser maker of a built-in NDJSON or JSON-RPC format, which can report malformed
    lines and invalid JSON-RPC messages to an ``OnDecodeError`` instead of raising or skipping
    them. A plain call makes a parser that raises."""

    __slots__ = ("_make",)

    def __init__(self, make: Callable[[OnDecodeError | None], Parser]) -> None:
        self._make = make

    def __call__(self) -> Parser:
        return self._make(None)

    def reporting(self, on_decode_error: OnDecodeError) -> Parser:
        return self._make(on_decode_error)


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
        ``MaxBufferSizeExceeded`` when a framed format holds more than its
        buffer limit of an unfinished message. With ``on_decode_error``, the
        NDJSON formats hand it each malformed line instead, so the lines
        around it still decode, and the JSON-RPC formats each value that is not a
        message (``JsonRpcDecodeError``); other formats and failures still raise."""
        make = self._make_unsafe
        if on_decode_error is not None and isinstance(make, _Framed):
            return make.reporting(on_decode_error)
        return make()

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
    """An ndjson frame grew past ``max_buffer_size`` characters."""

    max_buffer_size: int

    @property
    def message(self) -> str:
        return f"RPC serialization buffer exceeded the maximum size of {self.max_buffer_size}"


@dataclass(eq=False)
class NdjsonDecodeError(TaggedError):
    """A line of an ndjson stream is not JSON."""

    cause: object


@dataclass(eq=False)
class JsonRpcDecodeError(NdjsonDecodeError):
    """A JSON value that is not a JSON-RPC message or batch, such as ``42``, ``{}`` or ``[]``
    (Effect's ``JsonRpcDecodeError``). A server answers it with ``-32600 Invalid Request``. A
    kind of ``NdjsonDecodeError`` so that an ``OnDecodeError`` receives it."""

    cause: object = None


def _report_invalid(on_decode_error: OnDecodeError | None) -> Callable[[], None] | None:
    if on_decode_error is None:
        return None
    return lambda: on_decode_error(JsonRpcDecodeError())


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


class _NdjsonParser:
    """Lines of JSON across frames. The unfinished line is kept as pieces with its length,
    and each arriving frame is searched once, so a line trickled in small frames costs linear
    time (Effect's parser searches its whole buffer again for every frame)."""

    __slots__ = ("_decoder", "_max", "_on_decode_error", "_pending", "_pending_length")

    def __init__(
        self, max_buffer_size: MaxBufferSize, on_decode_error: OnDecodeError | None = None
    ) -> None:
        self._max = max_buffer_size
        self._on_decode_error = on_decode_error
        self._pending: list[str] = []
        self._pending_length = 0
        self._decoder = text_decoder()

    def _exceeded(self, size: int) -> bool:
        return isinstance(self._max, int) and size > self._max

    def _drop_pending(self) -> None:
        self._pending = []
        self._pending_length = 0

    def _reset(self) -> None:
        """Forgets the connection's partial input, including a character split across frames,
        so the data after a failed decode starts clean."""
        self._drop_pending()
        self._decoder.reset()

    def _fail_max(self) -> MaxBufferSizeExceeded:
        self._reset()
        return MaxBufferSizeExceeded(cast("int", self._max))

    def _parse(self, line: str, items: list[object]) -> None:
        line = line.removesuffix("\r")
        if not line:
            return
        try:
            items.append(parse(line))
        except ValueError as cause:
            if not line.strip(" \t"):
                return
            error = NdjsonDecodeError(cause)
            if self._on_decode_error is None:
                self._reset()
                raise error from cause
            self._on_decode_error(error)

    def decode(self, data: Frame, /) -> list[object]:
        text = data if isinstance(data, str) else self._decoder.decode(data)
        items: list[object] = []
        position = 0
        newline = text.find("\n")
        while newline != -1:
            if self._exceeded(self._pending_length + newline - position):
                raise self._fail_max()
            if self._pending:
                self._pending.append(text[position:newline])
                line = "".join(self._pending)
                self._drop_pending()
            else:
                line = text[position:newline]
            self._parse(line, items)
            position = newline + 1
            newline = text.find("\n", position)
        if position < len(text):
            self._pending.append(text[position:])
            self._pending_length += len(text) - position
            if self._exceeded(self._pending_length):
                raise self._fail_max()
        return items

    def encode(self, response: object, /) -> Frame | None:
        if isinstance(response, list):
            messages = cast("list[object]", response)
            if not messages:
                return None
            return "".join(stringify(message) + "\n" for message in messages)
        return stringify(response) + "\n"


def make_ndjson(
    *, max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE
) -> RpcSerializationService:
    """One JSON value per line. A line longer than ``max_buffer_size``
    characters (16 MiB by default; ``"unbounded"`` for no limit) fails the
    decode with ``MaxBufferSizeExceeded``; a line that is not JSON with
    ``NdjsonDecodeError``. Blank lines are skipped."""
    return RpcSerializationService(
        make_unsafe=_Framed(
            lambda on_decode_error: _NdjsonParser(max_buffer_size, on_decode_error)
        ),
        content_type="application/x-ndjson",
        includes_framing=True,
        codec_for=_codec_for_json,
    )


ndjson = make_ndjson()


class _JsonRpcParser:
    __slots__ = ("_batches", "_control_messages", "_on_invalid", "_strict")

    def __init__(
        self, control_messages: bool, strict: bool, on_decode_error: OnDecodeError | None
    ) -> None:
        self._batches: Batches = {}
        self._control_messages = control_messages
        self._strict = strict
        self._on_invalid = _report_invalid(on_decode_error)

    def decode(self, data: Frame, /) -> list[object]:
        return decode_json_rpc(
            parse(_text(data)),
            self._batches,
            control_messages=self._control_messages,
            strict=self._strict,
            on_invalid=self._on_invalid,
        )

    def encode(self, response: object, /) -> Frame | None:
        encoded = encode_json_rpc(response, self._batches, strict=self._strict)
        return None if encoded is None else stringify(encoded)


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
    chunks and encoded causes."""
    return RpcSerializationService(
        make_unsafe=_Framed(
            lambda on_decode_error: _JsonRpcParser(control_messages, strict, on_decode_error)
        ),
        content_type=content_type,
        includes_framing=False,
        codec_for=_codec_for_json,
        supports_control_messages=not strict,
    )


class _NdJsonRpcParser:
    __slots__ = ("_batches", "_control_messages", "_on_invalid", "_parser", "_strict")

    def __init__(
        self,
        max_buffer_size: MaxBufferSize,
        control_messages: bool,
        strict: bool,
        on_decode_error: OnDecodeError | None,
    ) -> None:
        self._parser = _NdjsonParser(max_buffer_size, on_decode_error)
        self._batches: Batches = {}
        self._control_messages = control_messages
        self._strict = strict
        self._on_invalid = _report_invalid(on_decode_error)

    def decode(self, data: Frame, /) -> list[object]:
        frames = self._parser.decode(data)
        messages: list[object] = []
        for frame in frames:
            messages.extend(
                decode_json_rpc(
                    frame,
                    self._batches,
                    control_messages=self._control_messages,
                    strict=self._strict,
                    on_invalid=self._on_invalid,
                )
            )
        return messages

    def encode(self, response: object, /) -> Frame | None:
        encoded = encode_json_rpc(response, self._batches, strict=self._strict)
        return None if encoded is None else self._parser.encode(encoded)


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
            lambda on_decode_error: _NdJsonRpcParser(
                max_buffer_size, control_messages, strict, on_decode_error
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


def _schema_binary_parser(max_frame_size: int | None) -> Parser:
    reader = schema_binary.parser(EncodedSchema, fingerprint=True, max_frame_size=max_frame_size)
    writer = schema_binary.encoder(EncodedSchema, fingerprint=True)

    class _SchemaBinaryParser:
        def decode(self, data: Frame, /) -> list[object]:
            return reader.feed_sync(text_encode(data) if isinstance(data, str) else data)

        def encode(self, response: object, /) -> Frame | None:
            if not isinstance(response, list):
                return writer.encode(response)
            messages = cast("list[object]", response)
            return writer.encode_many(messages) if messages else None

    return _SchemaBinaryParser()


def make_schema_binary(
    *,
    max_frame_size: MaxFrameSize = _SCHEMA_BINARY_MAX_FRAME_SIZE,
    fingerprint_payloads: bool = False,
    max_expanded_size: int | None = schema_binary.DEFAULT_MAX_EXPANDED_SIZE,
) -> RpcSerializationService:
    """``encoding.schema_binary`` over RPC, with Effect's wire format.
    ``max_frame_size`` limits a frame a parser buffers, and
    ``max_expanded_size`` the values one payload's back-references name when
    its schema has checks (``schema_binary.to_codec``). Values are written in
    the default mode, whose schemas can evolve compatibly; with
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
        make_unsafe=lambda: _schema_binary_parser(limit),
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
