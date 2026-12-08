"""Ports of Effect's ``ai/openai/test/OpenAiTranscriptionModel.test.ts``.

Each docstring is the Effect test title. Recordings are answered by a mocked
``HttpClient``; live sessions run against an in-memory ``WebSocketLike``
that answers the frames the model sends, as Effect's ``FakeWebSocket``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

import pyfect as fx
from pyfect import duration as D
from pyfect import layer as L
from pyfect import stream as St
from pyfect import testing
from pyfect.ai import ai_error as E
from pyfect.ai import transcription_model as TM
from pyfect.ai.openai import client
from pyfect.ai.openai import transcription_model as OTM
from pyfect.ai.transcription_model import AudioFormat, Recording, SegmentUpdate
from pyfect.http.body import File, FormData
from pyfect.http.request import HttpClientRequest
from pyfect.http.url import parse as parse_url
from pyfect.redacted import make as redact
from pyfect.socket import WebSocketConstructor
from pyfect.socket._web_socket import Listener, WebSocketClientOptions, WebSocketEvent

from ._ai_http import MockHttp, json_response, unexpected

FORMAT = AudioFormat("pcm16", sample_rate=24000, channels=1)

# --- wire fixtures, in the shapes of OpenAI's API reference ------------------------------

VERBOSE_JSON_RESPONSE: dict[str, Any] = {
    "task": "transcribe",
    "language": "english",
    "duration": 8.470000267028809,
    "text": "The beach was a popular spot on a hot summer day. People were swimming in the ocean.",
    "segments": [
        {
            "id": 0,
            "seek": 0,
            "start": 0.0,
            "end": 3.319999933242798,
            "text": " The beach was a popular spot on a hot summer day.",
            "tokens": [
                50364,
                440,
                7534,
                390,
                257,
                3743,
                4008,
                322,
                257,
                2368,
                4266,
                786,
                13,
                50530,
            ],
            "temperature": 0.0,
            "avg_logprob": -0.2860786020755768,
            "compression_ratio": 1.2363636493682861,
            "no_speech_prob": 0.00985,
        }
    ],
    "usage": {"type": "duration", "seconds": 9},
}

COMMITTED = {
    "type": "input_audio_buffer.committed",
    "event_id": "event_005",
    "previous_item_id": None,
    "item_id": "item_003",
}

CLEARED = {"type": "input_audio_buffer.cleared", "event_id": "event_009"}

COMPLETED = {
    "type": "conversation.item.input_audio_transcription.completed",
    "event_id": "event_010",
    "item_id": "item_003",
    "content_index": 0,
    "transcript": "Hello, how are you?",
    "usage": {"type": "tokens", "total_tokens": 22, "input_tokens": 13, "output_tokens": 9},
}

REALTIME_EVENTS: list[dict[str, Any]] = [
    {
        "type": "session.created",
        "event_id": "event_001",
        "session": {"type": "transcription", "id": "sess_001"},
    },
    {
        "type": "session.updated",
        "event_id": "event_002",
        "session": {"type": "transcription", "id": "sess_001"},
    },
    {
        "type": "input_audio_buffer.speech_started",
        "event_id": "event_003",
        "audio_start_ms": 320,
        "item_id": "item_003",
    },
    {
        "type": "input_audio_buffer.speech_stopped",
        "event_id": "event_004",
        "audio_end_ms": 1840,
        "item_id": "item_003",
    },
    COMMITTED,
    {
        "type": "conversation.item.input_audio_transcription.delta",
        "event_id": "event_006",
        "item_id": "item_003",
        "content_index": 0,
        "delta": "Hello,",
    },
    {
        "type": "conversation.item.input_audio_transcription.delta",
        "event_id": "event_007",
        "item_id": "item_003",
        "content_index": 0,
        "delta": " how are",
    },
    # The reply to the closing commit, which found nothing left to commit.
    {
        "type": "error",
        "event_id": "event_008",
        "error": {
            "type": "invalid_request_error",
            "code": "input_audio_buffer_commit_empty",
            "message": "Error committing input audio buffer: buffer too small.",
            "param": None,
            "event_id": "effect_flush_commit",
        },
    },
    CLEARED,
    COMPLETED,
]

# --- fakes ------------------------------------------------------------------------------


class FakeWebSocket:
    def __init__(
        self,
        url: str,
        options: WebSocketClientOptions,
        on_send: Callable[[dict[str, Any], FakeWebSocket], None],
    ) -> None:
        self.url = url
        self.headers = dict(options.headers or {})
        self.on_send = on_send
        self.state = 1
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.listeners: list[tuple[str, Listener]] = []

    @property
    def ready_state(self) -> int:
        return self.state

    def add_event_listener(self, type: Any, listener: Listener, *, once: bool = False) -> None:
        self.listeners.append((type, listener))

    def remove_event_listener(self, type: Any, listener: Listener) -> None:
        self.listeners = [e for e in self.listeners if e != (type, listener)]

    def send(self, data: bytes | str) -> None:
        frame = json.loads(data)
        self.sent.append(frame)
        self.on_send(frame, self)

    def close(self, code: int | None = None, reason: str | None = None) -> None:
        self.closed = True
        self.state = 3

    def receive(self, *frames: dict[str, Any]) -> None:
        for frame in frames:
            self.emit("message", WebSocketEvent(type="message", data=json.dumps(frame)))

    def drop(self) -> None:
        self.state = 3
        self.emit("close", WebSocketEvent(type="close", code=1006))

    def emit(self, type: str, event: WebSocketEvent) -> None:
        for kind, listener in list(self.listeners):
            if kind == type:
                listener(event)


class FakeServer:
    def __init__(self, on_send: Callable[[dict[str, Any], FakeWebSocket], None]) -> None:
        self.sockets: list[FakeWebSocket] = []

        def connect(url: str, options: WebSocketClientOptions) -> FakeWebSocket:
            socket = FakeWebSocket(url, options, on_send)
            self.sockets.append(socket)
            return socket

        self.layer = L.succeed(WebSocketConstructor, connect)


def _ignore(_: dict[str, Any], __: FakeWebSocket) -> None:
    pass


def _client(mock: MockHttp) -> L.Layer[client.OpenAiClient]:
    return client.layer(api_key=redact("sk-test-key")).pipe(L.provide(mock.layer))


def _live(
    server: FakeServer, effect: fx.Effect[Any, Any, Any], config: OTM.ModelConfig | None = None
) -> fx.Effect[Any, Any]:
    return (
        effect.pipe(fx.provide(OTM.layer_realtime(model="gpt-4o-transcribe", config=config)))
        .pipe(fx.provide(_client(unexpected())))
        .pipe(fx.provide(server.layer))
    )


def run_live(
    server: FakeServer, config: OTM.ModelConfig | None = None
) -> fx.Effect[list[SegmentUpdate], Any]:
    """A session whose audio ends with the turn still open."""
    return _live(
        server,
        TM.transcribe_live(St.make(bytes([1, 2])), format=FORMAT).run_collect(),
        config,
    )


@pytest.mark.parametrize(
    ("media_type", "data", "extension"),
    [("audio/mpeg", bytes([1, 2, 3]), "mp3"), ("audio/webm;codecs=opus", "AQID", "webm")],
    ids=["audio/mpeg", "audio/webm;codecs=opus"],
)
@testing.effect
def test_posts_multipart_form_data(media_type: str, data: str | bytes, extension: str):
    """posts $mediaType as multipart form data and maps the response"""
    requests: list[HttpClientRequest] = []

    def respond(request: HttpClientRequest) -> fx.Effect[Any, Any]:
        requests.append(request)
        return fx.succeed(json_response(request, VERBOSE_JSON_RESPONSE))

    response = yield from (
        TM.transcribe(Recording(media_type=media_type, data=data), language="en")
        .pipe(
            fx.provide(
                OTM.layer(
                    model="whisper-1",
                    config={
                        "response_format": "verbose_json",
                        "timestamp_granularities": ["segment"],
                    },
                )
            )
        )
        .pipe(fx.provide(_client(MockHttp(respond))))
    )

    (request,) = requests
    assert request.url == "https://api.openai.com/v1/audio/transcriptions"
    body = request.body
    assert isinstance(body, FormData)
    (file,) = body.get_all("file")
    assert isinstance(file, File)
    assert file.name == f"audio.{extension}"
    assert file.content == bytes([1, 2, 3])
    assert [entry for entry in body.entries if entry[0] != "file"] == [
        ("model", "whisper-1"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "segment"),
        ("language", "en"),
    ]

    assert response.text == VERBOSE_JSON_RESPONSE["text"]
    assert response.language == "english"
    assert response.duration == D.seconds(VERBOSE_JSON_RESPONSE["duration"])
    segment = VERBOSE_JSON_RESPONSE["segments"][0]
    assert response.segments == (TM.Segment(segment["text"], D.zero, D.seconds(segment["end"])),)
    assert response.usage.audio_duration == D.seconds(9)
    openai: Any = response.metadata["openai"]
    assert openai["segments"][0]["no_speech_prob"] == 0.00985


@testing.effect
def test_fails_for_a_recording_given_as_a_url():
    """fails for a recording given as a URL"""
    error = yield from (
        TM.transcribe(
            Recording(media_type="audio/mpeg", data=parse_url("https://example.com/call.mp3"))
        )
        .flip()
        .pipe(fx.provide(OTM.layer(model="whisper-1")))
        .pipe(fx.provide(_client(unexpected())))
    )
    assert isinstance(error.reason, E.InvalidUserInputError)


@testing.effect
def test_runs_a_realtime_transcription_session():
    """transcribeLive / runs a realtime transcription session"""

    def on_send(frame: dict[str, Any], socket: FakeWebSocket) -> None:
        if frame["type"] == "input_audio_buffer.clear":
            socket.receive(*REALTIME_EVENTS)

    server = FakeServer(on_send)
    updates = yield from (
        TM.transcribe_live(St.make(bytes([1, 2]), bytes([3, 4])), format=FORMAT, language="en")
        .run_collect()
        .pipe(
            fx.provide(OTM.layer_realtime(model="gpt-4o-transcribe", config={"prompt": "Effect"}))
        )
        .pipe(fx.provide(_client(unexpected())))
        .pipe(fx.provide(server.layer))
    )

    start = D.millis(320)
    end = D.millis(1840)
    assert updates == [
        SegmentUpdate("item_003", "Hello,", False, start, end),
        SegmentUpdate("item_003", "Hello, how are", False, start, end),
        # The completed transcript replaces the concatenated deltas.
        SegmentUpdate("item_003", "Hello, how are you?", True, start, end),
    ]

    socket = server.sockets[0]
    assert socket.url == "wss://api.openai.com/v1/realtime?intent=transcription"
    assert socket.headers["authorization"] == "Bearer sk-test-key"
    assert socket.closed
    assert socket.sent == [
        {
            "type": "session.update",
            "session": {
                "type": "transcription",
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "transcription": {
                            "model": "gpt-4o-transcribe",
                            "language": "en",
                            "prompt": "Effect",
                        },
                        "turn_detection": {"type": "server_vad"},
                    }
                },
            },
        },
        {"type": "input_audio_buffer.append", "audio": "AQI="},
        {"type": "input_audio_buffer.append", "audio": "AwQ="},
        {"type": "input_audio_buffer.commit", "event_id": "effect_flush_commit"},
        {"type": "input_audio_buffer.clear", "event_id": "effect_flush_clear"},
    ]


@testing.effect
def test_fails_with_a_retryable_error_when_the_connection_drops():
    """transcribeLive / fails with a retryable error when the connection drops"""

    def on_send(frame: dict[str, Any], socket: FakeWebSocket) -> None:
        if frame["type"] == "input_audio_buffer.append":
            socket.drop()

    server = FakeServer(on_send)
    error = yield from _live(
        server,
        TM.transcribe_live(St.make(bytes([1, 2])).concat(St.never), format=FORMAT)
        .run_drain()
        .flip(),
    )
    assert isinstance(error.reason, E.NetworkError)
    assert error.is_retryable


@testing.effect
def test_fails_for_an_audio_format_the_session_cannot_take():
    """transcribeLive / fails for an audio format the session cannot take"""
    server = FakeServer(_ignore)
    error = yield from _live(
        server,
        TM.transcribe_live(St.empty, format=AudioFormat("pcm16", sample_rate=16000, channels=1))
        .run_drain()
        .flip(),
    )
    assert isinstance(error.reason, E.InvalidUserInputError)
    assert server.sockets == []


@testing.effect
def test_waits_for_a_turn_announced_after_the_clear_is_acknowledged():
    """transcribeLive / waits for a turn announced after the clear is acknowledged"""
    server = FakeServer(_ignore)
    fiber = yield from run_live(server).fork()
    yield from testing.adjust("0 millis")
    socket = server.sockets[0]
    socket.receive(CLEARED)
    yield from testing.adjust("0 millis")
    socket.receive(COMMITTED)
    yield from testing.adjust("10 seconds")
    socket.receive(COMPLETED)
    assert (yield from fiber.join()) == [
        SegmentUpdate("item_003", "Hello, how are you?", True),
    ]


@testing.effect
def test_fails_when_the_closing_commit_is_rejected():
    """transcribeLive / fails when the closing commit is rejected"""

    def on_send(frame: dict[str, Any], socket: FakeWebSocket) -> None:
        if frame["type"] == "input_audio_buffer.commit":
            socket.receive(
                {
                    "type": "error",
                    "event_id": "event_001",
                    "error": {
                        "type": "server_error",
                        "code": None,
                        "message": "The server had an error while processing your request.",
                        "param": None,
                        "event_id": frame["event_id"],
                    },
                }
            )
        if frame["type"] == "input_audio_buffer.clear":
            socket.receive(CLEARED)

    error = yield from run_live(FakeServer(on_send)).flip()
    assert isinstance(error.reason, E.InternalProviderError)


@testing.effect
def test_fails_at_the_flush_deadline_while_the_session_keeps_sending():
    """transcribeLive / fails at the flush deadline while the session keeps sending without a
    final"""
    server = FakeServer(_ignore)
    fiber = yield from run_live(server, {"realtime": {"flush_timeout": "5 seconds"}}).fork()
    yield from testing.adjust("0 millis")
    socket = server.sockets[0]
    socket.receive(COMMITTED)
    yield from testing.adjust("0 millis")
    socket.receive(CLEARED)
    for i in range(4):
        yield from testing.adjust("1 second")
        socket.receive(
            {
                "type": "conversation.item.input_audio_transcription.delta",
                "event_id": f"event_delta_{i}",
                "item_id": "item_003",
                "content_index": 0,
                "delta": " still",
            }
        )
    assert fiber.poll_unsafe() is None
    assert not socket.closed

    yield from testing.adjust("1 second")
    error = yield from fiber.join().flip()
    assert isinstance(error.reason, E.NetworkError)
    assert error.is_retryable
    assert socket.closed
