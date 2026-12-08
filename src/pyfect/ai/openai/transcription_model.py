"""OpenAI as a ``TranscriptionModel`` (Effect's ``OpenAiTranscriptionModel``).

Recordings go to the transcriptions endpoint. Live audio goes to a Realtime
transcription session over a WebSocket, which ``layer_realtime`` and
``model_realtime`` add; live transcription supports only models with
server-side turn detection::

    program.pipe(fx.provide(transcription_model.model("gpt-4o-transcribe").layer))

The top-level ``Config`` fields configure the transcriptions endpoint;
``language`` and ``prompt`` apply to live sessions too, and ``realtime``
holds what only live sessions have: turn detection (``server_vad`` by
default), noise reduction, ``include``, and ``flush_timeout``, how long a
session has to deliver the remaining transcripts once the audio has ended
(30 seconds by default).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Never, NotRequired, TypedDict, cast

import pyfect as fx
from pyfect import duration as D
from pyfect import layer as L
from pyfect import stream as St
from pyfect._core import Effect
from pyfect._json_text import parse as parse_json_text
from pyfect._url import Url
from pyfect.ai import _provider as P
from pyfect.ai import ai_error
from pyfect.ai import model as M
from pyfect.ai import transcription_model as TM
from pyfect.ai.ai_error import AiError
from pyfect.ai.openai import _schema as W
from pyfect.ai.openai._errors import ERRORS, status_from_error_type
from pyfect.ai.openai.client import OpenAiClient
from pyfect.ai.openai.client import Service as ClientService
from pyfect.ai.openai.config import OpenAiConfig
from pyfect.context import Tag
from pyfect.encoding import base64
from pyfect.http import request as http_request
from pyfect.http.body import File
from pyfect.http.error import HttpClientError
from pyfect.queue import Queue
from pyfect.result import Ok
from pyfect.socket import (
    SocketError,
    WebSocketConstructor,
    WebSocketConstructorService,
    make_web_socket,
)
from pyfect.stream import Stream

type Model = Literal[
    "whisper-1",
    "gpt-transcribe",
    "gpt-4o-transcribe",
    "gpt-4o-mini-transcribe",
    "gpt-4o-transcribe-diarize",
]
"""Model names (any other string is accepted too)."""


class RealtimeConfig(TypedDict, total=False):
    """What only live sessions have. ``noise_reduction`` set to ``None``
    sends ``null`` (no reduction); left out, OpenAI's default applies."""

    turn_detection: W.ServerVad | W.SemanticVad
    noise_reduction: W.NoiseReduction | None
    include: Sequence[Literal["item.input_audio_transcription.logprobs"]]
    flush_timeout: D.Input


class ConfigService(TypedDict, total=False):
    """OpenAI transcription options: the transcriptions endpoint's fields
    and the live sessions' ``realtime`` settings."""

    model: str
    language: str
    prompt: str
    response_format: Literal["json", "verbose_json", "diarized_json"]
    temperature: float
    include: Sequence[Literal["logprobs"]]
    timestamp_granularities: Sequence[Literal["word", "segment"]]
    chunking_strategy: Literal["auto"] | W.ServerVadChunking
    known_speaker_names: Sequence[str]
    known_speaker_references: Sequence[str]
    realtime: RealtimeConfig


type ModelConfig = ConfigService | Mapping[str, Any]


class Config(Tag[ConfigService], key="@effect/ai-openai/OpenAiTranscriptionModel/Config"):
    """Per-request overrides of the model's options."""


class _Segment(TypedDict):
    id: int | float | str
    start: float
    end: float
    text: str
    speaker: NotRequired[str]
    avg_logprob: NotRequired[float]
    compression_ratio: NotRequired[float]
    no_speech_prob: NotRequired[float]


class OpenAiMetadata(TypedDict, total=False):
    """What ``TranscribeResponse.metadata["openai"]`` holds: the languages
    detected, the segments as OpenAI returned them (with speaker labels
    when diarized), words and log probabilities."""

    languages: list[str]
    segments: list[_Segment]
    words: list[W.TranscriptionWord]
    logprobs: list[W.TranscriptionLogprob]


def _config(model: str, config: ModelConfig | None) -> Effect[ConfigService]:
    return P.current_config(Config, {"model": model}, config)


def _invalid_input(method: str, description: str) -> AiError:
    return ai_error.make(
        module="OpenAiTranscriptionModel",
        method=method,
        reason=ai_error.InvalidUserInputError(description=description),
    )


# --- recordings -------------------------------------------------------------------------

_EXTENSIONS = {
    "audio/mpeg": "mp3",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/x-m4a": "m4a",
}


def _bytes(data: str | bytes) -> bytes | None:
    if isinstance(data, str):
        decoded = base64.decode(data)
        return decoded.value if isinstance(decoded, Ok) else None
    return bytes(data)


def _file_name(audio: TM.Recording) -> str:
    if audio.file_name is not None:
        return audio.file_name
    # Media types can carry parameters, as in `audio/webm;codecs=opus`.
    media_type = audio.media_type.split(";", 1)[0].strip()
    extension = _EXTENSIONS.get(media_type) or media_type[media_type.find("/") + 1 :]
    return f"audio.{extension}"


def _metadata(response: W.CreateTranscriptionResponse) -> OpenAiMetadata:
    metadata: OpenAiMetadata = {}
    if "languages" in response:
        metadata["languages"] = [language["code"] for language in response["languages"]]
    if "segments" in response:
        metadata["segments"] = [cast("_Segment", dict(s)) for s in response["segments"]]
    if "words" in response:
        metadata["words"] = list(response["words"])
    if "logprobs" in response:
        metadata["logprobs"] = list(response["logprobs"])
    return metadata


def _usage(response: W.CreateTranscriptionResponse) -> TM.TranscriptionUsage | None:
    usage = response.get("usage")
    if usage is None:
        return None
    if usage["type"] == "tokens":
        tokens = usage
        return TM.TranscriptionUsage(
            input_tokens=tokens["input_tokens"], output_tokens=tokens["output_tokens"]
        )
    return TM.TranscriptionUsage(audio_duration=D.seconds(usage["seconds"]))


def _provider_response(response: W.CreateTranscriptionResponse) -> TM.ProviderResponse:
    languages = response.get("languages")
    language = response.get("language")
    if language is None and languages:
        language = languages[0]["code"]
    duration = response.get("duration")
    segments = response.get("segments")
    return TM.ProviderResponse(
        text=response["text"],
        language=language,
        duration=None if duration is None else D.seconds(duration),
        segments=None
        if segments is None
        else [TM.Segment(s["text"], D.seconds(s["start"]), D.seconds(s["end"])) for s in segments],
        usage=_usage(response),
        metadata=cast("TM.TranscribeResponseMetadata", {"openai": _metadata(response)}),
    )


def _transcribe(client: ClientService, model: str, config: ModelConfig | None) -> TM.Transcribe:
    def transcribe(options: TM.TranscribeOptions) -> Effect[TM.ProviderResponse, AiError]:
        audio = options.audio
        if isinstance(audio.data, Url):
            return fx.fail(
                _invalid_input("transcribe", "OpenAI cannot transcribe a recording from a URL")
            )
        content = _bytes(audio.data)
        if content is None:
            return fx.fail(_invalid_input("transcribe", "The recording is not valid base64"))
        file = File(content, _file_name(audio), audio.media_type)

        def send(current: ConfigService) -> Effect[W.CreateTranscriptionResponse, AiError]:
            fields = {k: v for k, v in current.items() if k != "realtime"}
            if options.language is not None:
                fields["language"] = options.language
            return client.create_transcription(cast("Any", {**fields, "file": file}))

        return _config(model, config).flat_map(send).map(_provider_response)

    return transcribe


# --- live -------------------------------------------------------------------------------

_COMMIT_EVENT_ID = "effect_flush_commit"
_CLEAR_EVENT_ID = "effect_flush_clear"
_DEFAULT_FLUSH_TIMEOUT = "30 seconds"


def _realtime_error(error: W.RealtimeError) -> AiError:
    error_type = error.get("type")
    code = error.get("code")
    description = error.get("message") or code or "Realtime transcription failed"
    return ai_error.make(
        module="OpenAiTranscriptionModel",
        method="transcribeLive",
        reason=ai_error.reason_from_http_status(
            status=status_from_error_type(error_type),
            description=description,
            metadata={"openai": {"errorCode": code, "errorType": error_type, "requestId": None}},
        ),
    )


def _realtime_format(
    format: TM.AudioFormat,
) -> W.RealtimePcmFormat | W.RealtimeG711Format | None:
    if format.channels != 1:
        return None
    if format.encoding == "pcm16":
        return {"type": "audio/pcm", "rate": 24000} if format.sample_rate == 24000 else None
    if format.sample_rate != 8000:
        return None
    return {"type": "audio/pcmu" if format.encoding == "mulaw" else "audio/pcma"}


def _session(
    model: str,
    config: ConfigService,
    input_format: W.RealtimePcmFormat | W.RealtimeG711Format,
    language: str | None,
) -> W.RealtimeTranscriptionSession:
    realtime: RealtimeConfig = config.get("realtime") or {}
    transcription: W.RealtimeTranscription = {"model": model}
    language = language if language is not None else config.get("language")
    if language is not None:
        transcription["language"] = language
    if "prompt" in config:
        transcription["prompt"] = config["prompt"]
    audio_input: W.RealtimeAudioInput = {
        "format": input_format,
        "transcription": transcription,
        "turn_detection": realtime.get("turn_detection") or {"type": "server_vad"},
    }
    if "noise_reduction" in realtime:
        audio_input["noise_reduction"] = realtime["noise_reduction"]
    session: W.RealtimeTranscriptionSession = {
        "type": "transcription",
        "audio": {"input": audio_input},
    }
    if "include" in realtime:
        session["include"] = realtime["include"]
    return session


type _Commit = Literal["unsent", "sent", "committed", "empty"]


class _LiveState:
    """What a live session has heard: segment text and times, turns that
    started but are not committed (``open``), committed turns without a
    final transcript (``pending``), and how the closing commit went."""

    def __init__(self, output: Queue[Any, Any]) -> None:
        self.output = output
        self.commit: _Commit = "unsent"
        self.cleared = False
        self.segments: dict[str, dict[str, Any]] = {}
        self.open: set[str] = set()
        self.pending: set[str] = set()

    def settled(self) -> bool:
        committed = self.commit == "empty" or (self.commit == "committed" and self.cleared)
        return committed and not self.open and not self.pending

    def segment(self, id: str) -> dict[str, Any]:
        return self.segments.setdefault(id, {"text": ""})

    def emit(self, id: str, final: bool) -> None:
        state = self.segment(id)
        self.output.offer_unsafe(
            TM.SegmentUpdate(id, state["text"], final, state.get("start"), state.get("end"))
        )

    def handle(self, event: W.RealtimeTranscriptionServerEvent) -> AiError | None:
        """Read one event; the error that ends the session, if it does."""
        match event["type"]:
            case "input_audio_buffer.speech_started":
                started = event
                self.segment(started["item_id"])["start"] = D.millis(started["audio_start_ms"])
                self.open.add(started["item_id"])
            case "input_audio_buffer.speech_stopped":
                stopped = event
                self.segment(stopped["item_id"])["end"] = D.millis(stopped["audio_end_ms"])
            case "input_audio_buffer.committed":
                item = event["item_id"]
                self.open.discard(item)
                self.pending.add(item)
                if self.commit == "sent":
                    # The closing commit takes whatever turn was still open.
                    self.commit = "committed"
                    self.open.clear()
            case "input_audio_buffer.cleared":
                self.cleared = True
            case "conversation.item.input_audio_transcription.delta":
                delta = event
                item = delta["item_id"]
                self.pending.add(item)
                self.segment(item)["text"] += delta.get("delta", "")
                self.emit(item, final=False)
            case "conversation.item.input_audio_transcription.completed":
                completed = event
                item = completed["item_id"]
                self.segment(item)["text"] = completed["transcript"]
                self.emit(item, final=True)
                self.pending.discard(item)
                self.segments.pop(item, None)
            case "conversation.item.input_audio_transcription.failed":
                return _realtime_error(event["error"])
            case "error":
                error = event["error"]
                answers = error.get("event_id")
                # Turn detection had already committed all the audio.
                if (
                    answers == _COMMIT_EVENT_ID
                    and error.get("code") == "input_audio_buffer_commit_empty"
                ):
                    self.commit = "empty"
                    return None
                # The clear only marks the reply to a commit that took audio.
                if answers == _CLEAR_EVENT_ID and self.commit == "empty":
                    return None
                return _realtime_error(error)
        return None


def _preparation_failed(error: object) -> Effect[Never, AiError]:
    if isinstance(error, HttpClientError):
        return ERRORS.http_error(error, "transcribeLive")
    return fx.die(error)


def _read_event(message: object) -> W.RealtimeTranscriptionServerEvent | None:
    text = message.decode(errors="replace") if isinstance(message, bytes) else message
    try:
        json = parse_json_text(cast("str", text))
    except ValueError:
        return None
    return W.parse_realtime_event(json)


class _TranscribeLive:
    """A Realtime transcription session per stream (see ``make_realtime``)."""

    __slots__ = ("_client", "_config", "_construct", "_model")

    def __init__(
        self,
        client: ClientService,
        construct: WebSocketConstructorService,
        model: str,
        config: ModelConfig | None,
    ) -> None:
        self._client = client
        self._construct = construct
        self._model = model
        self._config = config

    def __call__[E, R](
        self, options: TM.TranscribeLiveOptions[E, R]
    ) -> Stream[TM.SegmentUpdate, AiError | E, R]:
        def body(output: Queue[Any, Any]) -> Effect[object, Any, Any]:
            return _config(self._model, self._config).flat_map(
                lambda config: self._session(config, options, output)
            )

        stream: Stream[Any, Any, Any] = St.callback(body)
        return stream

    def _session(
        self,
        config: ConfigService,
        options: TM.TranscribeLiveOptions[Any, Any],
        output: Queue[Any, Any],
    ) -> Effect[object, Any, Any]:
        input_format = _realtime_format(options.format)
        if input_format is None:
            return fx.fail(
                _invalid_input(
                    "transcribeLive",
                    "OpenAI live transcription takes 24 kHz mono pcm16, "
                    "or 8 kHz mono mulaw or alaw",
                )
            )
        model = config.get("model", self._model)
        if model.startswith("gpt-live-transcribe"):
            return fx.fail(
                _invalid_input(
                    "transcribeLive",
                    "Live transcription needs server-side turn detection, which "
                    f"{model} does not have",
                )
            )
        realtime: RealtimeConfig = config.get("realtime") or {}
        flush_timeout = D.from_input_unsafe(realtime.get("flush_timeout", _DEFAULT_FLUSH_TIMEOUT))
        session = _session(model, config, input_format, options.language)
        client = self._client
        construct = self._construct

        @fx.gen
        def run():
            client_config = yield from P.client_config(OpenAiConfig)
            http = client.http_client
            if client_config is not None and client_config.transform_client is not None:
                http = client_config.transform_client(http)
            request = yield from http.preprocess(
                http_request.get("/realtime?intent=transcription")
            ).catch_all(_preparation_failed)
            url = re.sub(r"^http", "ws", request.url)

            def dropped(description: str) -> AiError:
                return ai_error.make(
                    module="OpenAiTranscriptionModel",
                    method="transcribeLive",
                    reason=ai_error.NetworkError(
                        reason="TransportError",
                        method=request.method,
                        url=url,
                        description=description,
                    ),
                )

            def socket_dropped(error: SocketError) -> AiError:
                return dropped(error.message)

            socket = yield from make_web_socket(url, headers=dict(request.headers.items())).pipe(
                fx.provide_service(WebSocketConstructor, construct)
            )
            writer = yield from socket.writer
            reader = yield from socket.reader.map_error(socket_dropped)

            def send(event: Mapping[str, object]) -> Effect[None, AiError]:
                return writer.write(P.dumps(event)).map_error(socket_dropped)

            state = _LiveState(output)

            def append(chunk: bytes) -> Effect[None, AiError]:
                return send({"type": "input_audio_buffer.append", "audio": base64.encode(chunk)})

            def audio_sent() -> None:
                state.commit = "sent"

            def flush_overdue() -> Effect[Never, AiError]:
                shown = flush_timeout.format()
                return fx.fail(dropped(f"Transcripts were still due {shown} after the audio ended"))

            # When the audio ends, commit what turn detection has not
            # committed yet. A `committed` event does not name the commit it
            # answers, so a clear follows: client events are answered in
            # order, and its reply means the commit has been answered too.
            flush: Effect[Never, AiError] = (
                send({"type": "input_audio_buffer.commit", "event_id": _COMMIT_EVENT_ID})
                .and_then(send({"type": "input_audio_buffer.clear", "event_id": _CLEAR_EVENT_ID}))
                .and_then(fx.never)
                .timeout_or_else(flush_timeout, flush_overdue)
            )
            sending: Effect[Never, Any, Any] = (
                send({"type": "session.update", "session": session})
                .and_then(options.audio.run_for_each(append))
                .and_then(fx.sync(audio_sent))
                .and_then(flush)
            )
            yield from sending.catch_cause(output.fail_cause).fork_scoped()

            while not state.settled():
                messages = yield from reader.pull.map_error(socket_dropped)
                for message in messages:
                    event = _read_event(message)
                    if event is None:
                        continue
                    error = state.handle(event)
                    if error is not None:
                        return (yield from fx.fail(error))
            yield from output.end()

        return run


def make(
    *, model: Model | str, config: ModelConfig | None = None
) -> Effect[TM.Service, Never, OpenAiClient]:
    """A ``TranscriptionModel`` for recordings; its live transcription fails
    with an ``InvalidUserInputError`` ``AiError``. OpenAI does not fetch
    audio, so a recording given as a ``Url`` fails with an
    ``InvalidUserInputError``; it reads the audio format from the file name,
    which without ``Recording.file_name`` is derived from the media type."""
    return OpenAiClient().flat_map(
        lambda client: TM.make(transcribe=_transcribe(client, model, config))
    )


def make_realtime(
    *, model: Model | str, config: ModelConfig | None = None
) -> Effect[TM.Service, Never, OpenAiClient | WebSocketConstructor]:
    """A ``TranscriptionModel`` for recordings and live audio.

    Each live stream opens its own Realtime transcription session and
    closes it when the stream ends. Segments follow OpenAI's server-side
    turn detection; their ``start`` and ``end`` are when it heard speech
    begin and stop. When the audio ends the session commits what turn
    detection has not, and the stream completes once OpenAI has answered
    that commit and every turn it announced has a final transcript; a
    commit OpenAI rejects for a reason other than having nothing left to
    commit fails the stream.

    PCM16 audio must be 24 kHz mono and G.711 audio 8 kHz mono; other
    formats, and ``gpt-live-transcribe`` (no turn detection), fail with an
    ``InvalidUserInputError``. Transcripts still due ``flush_timeout`` after
    the audio ended fail the stream with a retryable ``AiError``, even while
    the session keeps sending. A turn OpenAI announces only after the clear
    following the closing commit is acknowledged is not waited for, and a
    tail shorter than 100 ms is not transcribed."""

    @fx.gen
    def build():
        client = yield from OpenAiClient()
        construct = yield from WebSocketConstructor()
        return (
            yield from TM.make(
                transcribe=_transcribe(client, model, config),
                transcribe_live=_TranscribeLive(client, construct, model, config),
            )
        )

    return build


def layer(
    *, model: Model | str, config: ModelConfig | None = None
) -> L.Layer[TM.TranscriptionModel, Never, OpenAiClient]:
    """``TranscriptionModel`` for recordings (see ``make``)."""
    return L.effect(TM.TranscriptionModel, make(model=model, config=config))


def layer_realtime(
    *, model: Model | str, config: ModelConfig | None = None
) -> L.Layer[TM.TranscriptionModel, Never, OpenAiClient | WebSocketConstructor]:
    """``TranscriptionModel`` for recordings and live audio (see
    ``make_realtime``). The ``Authorization`` header goes through the
    ``WebSocketConstructor``, so it must be one that sends headers
    (``pyfect.socket.ws``)."""
    return L.effect(TM.TranscriptionModel, make_realtime(model=model, config=config))


def model(
    model: Model | str, *, config: ModelConfig | None = None
) -> M.Model[TM.TranscriptionModel, OpenAiClient]:
    """The recordings model as a ``Model`` (provider ``"openai"``)."""
    return M.make("openai", model, layer(model=model, config=config))


def model_realtime(
    model: Model | str, *, config: ModelConfig | None = None
) -> M.Model[TM.TranscriptionModel, OpenAiClient | WebSocketConstructor]:
    """The recordings and live audio model as a ``Model`` (provider
    ``"openai"``)."""
    return M.make("openai", model, layer_realtime(model=model, config=config))


def with_config_override(overrides: ConfigService) -> P.WithConfigOverride[ConfigService]:
    """Run an effect with ``overrides`` merged over the current ``Config``.
    Use with ``.pipe``."""
    return P.WithConfigOverride(Config, overrides)


__all__ = [
    "Config",
    "ConfigService",
    "Model",
    "ModelConfig",
    "OpenAiMetadata",
    "RealtimeConfig",
    "layer",
    "layer_realtime",
    "make",
    "make_realtime",
    "model",
    "model_realtime",
    "with_config_override",
]
