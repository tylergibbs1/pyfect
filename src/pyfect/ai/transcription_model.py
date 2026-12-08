"""Speech to text (Effect's ``TranscriptionModel``).

``transcribe`` turns a finished recording into text; ``transcribe_live``
turns a stream of raw audio bytes into segment updates. Failures are
``AiError`` values. A language hint is the only portable option: prompts,
vocabulary hints and the rest belong to each provider.
``transcribe_live_buffered`` wraps the live operation so the audio survives a
dropped connection.

``make(transcribe=..., transcribe_live=...)`` builds the service from a
provider's functions::

    response = yield from transcription_model.transcribe(
        Recording(media_type="audio/wav", data=wav_bytes), language="en"
    )
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal, Never, Protocol, overload

import pyfect as fx
from pyfect import duration as D
from pyfect import pull as _pull
from pyfect import schedule as _schedule
from pyfect import schema as S
from pyfect import stream as St
from pyfect._core import Effect
from pyfect._json_value import JsonValue
from pyfect._url import Url
from pyfect._wire_codec import key, wire_codec
from pyfect.ai import ai_error
from pyfect.cause import Cause
from pyfect.context import Tag
from pyfect.duration import Duration
from pyfect.errors import Done
from pyfect.queue import Queue
from pyfect.result import Ok
from pyfect.schedule import Schedule
from pyfect.stream import Stream
from pyfect.stream._base import require_stream


@dataclass(frozen=True)
class TranscriptionUsage:
    """What the provider reported a call used; ``None`` for what it did not
    report. Providers bill transcription by tokens, by audio duration, or
    both."""

    input_tokens: float | None = None
    output_tokens: float | None = None
    audio_duration: Duration | None = None


TRANSCRIPTION_USAGE = wire_codec(
    TranscriptionUsage,
    [
        key("inputTokens", "input_tokens", S.Finite, optional=True),
        key("outputTokens", "output_tokens", S.Finite, optional=True),
        key("audioDuration", "audio_duration", S.Duration, optional=True),
    ],
    identifier="effect/ai/TranscriptionModel/TranscriptionUsage",
)


@dataclass(frozen=True)
class Recording:
    """A finished recording. ``data`` is the audio as base64 text (a
    ``str``), as bytes, or as a ``Url`` the provider downloads. A provider
    that cannot take the form given fails with an ``InvalidUserInputError``
    ``AiError``."""

    media_type: str
    """The MIME type, such as ``"audio/wav"``; it may carry parameters
    (``"audio/webm;codecs=opus"``)."""
    data: str | bytes | Url
    file_name: str | None = None


@dataclass(frozen=True)
class TranscribeOptions:
    """What a provider is asked to transcribe: a recording and the language
    spoken in it, as an ISO 639-1 code such as ``"en"``."""

    audio: Recording
    language: str | None = None


@dataclass(frozen=True)
class Segment:
    """A timestamped part of a transcript; times are offsets from the start
    of the audio."""

    text: str
    start: Duration
    end: Duration


type TranscribeResponseMetadata = dict[str, JsonValue]
"""Details a provider reports beyond the portable response (word
timestamps, speaker labels, confidence), by provider name."""


def _metadata() -> TranscribeResponseMetadata:
    return {}


@dataclass(frozen=True)
class TranscribeResponse:
    """The transcript of a recording, with usage and provider metadata.
    ``language`` is as the provider reports it, a code or a name;
    ``duration`` is the recording's length."""

    text: str
    usage: TranscriptionUsage = field(default_factory=TranscriptionUsage)
    metadata: TranscribeResponseMetadata = field(default_factory=_metadata)
    language: str | None = None
    duration: Duration | None = None
    segments: tuple[Segment, ...] | None = None


@dataclass(frozen=True)
class ProviderResponse:
    """A provider's transcript. ``usage`` defaults to nothing reported and
    ``metadata`` to ``{}``."""

    text: str
    language: str | None = None
    duration: Duration | None = None
    segments: Sequence[Segment] | None = None
    usage: TranscriptionUsage | None = None
    metadata: TranscribeResponseMetadata | None = None


type Encoding = Literal["pcm16", "mulaw", "alaw"]


@dataclass(frozen=True)
class AudioFormat:
    """The format of a raw audio stream. ``"pcm16"`` is signed 16-bit
    little-endian PCM, ``"mulaw"`` and ``"alaw"`` are 8-bit G.711; channels
    are interleaved. ``sample_rate`` is samples per second per channel.
    Both numbers are positive whole numbers (``ValueError`` otherwise)::

        AudioFormat("pcm16", sample_rate=24000, channels=1)
    """

    encoding: Encoding
    sample_rate: int
    channels: int

    def __post_init__(self) -> None:
        for name in ("sample_rate", "channels"):
            value: object = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"AudioFormat.{name} must be a positive int, got {value!r}")

    @property
    def frame_size(self) -> int:
        """The bytes of one sample of every channel."""
        return self.channels * (2 if self.encoding == "pcm16" else 1)


@dataclass(frozen=True)
class TranscribeLiveOptions[E, R]:
    """What a provider is asked to transcribe live: raw audio in ``format``
    (chunks may split anywhere), and the language spoken in it."""

    audio: Stream[bytes, E, R]
    format: AudioFormat
    language: str | None = None


@dataclass(frozen=True)
class SegmentUpdate:
    """The current state of one segment of a live transcript.

    ``text`` is the whole text of the segment so far, not an addition:
    keep one entry per ``id`` and replace it on each update. A segment gets
    no update after one with ``final`` true. ``start`` and ``end`` are
    offsets from the start of the audio, set when the provider reports
    them."""

    _tag: ClassVar[Literal["SegmentUpdate"]] = "SegmentUpdate"
    id: str
    text: str
    final: bool
    start: Duration | None = None
    end: Duration | None = None


@dataclass(frozen=True)
class AudioDiscarded:
    """``transcribe_live_buffered`` dropped this much of the oldest buffered
    audio to stay within its maximum duration; it cannot be sent again
    after a reconnect."""

    _tag: ClassVar[Literal["AudioDiscarded"]] = "AudioDiscarded"
    duration: Duration


class Transcribe(Protocol):
    """A provider's transcription of a recording."""

    def __call__(
        self, options: TranscribeOptions, /
    ) -> Effect[ProviderResponse, ai_error.AiError]: ...


class TranscribeLive(Protocol):
    """A provider's live session: it lasts as long as the stream it returns.
    When the audio ends it flushes, emits the remaining final updates and
    completes; interrupting the stream closes the session; a dropped
    connection fails the stream instead of reconnecting."""

    def __call__[E, R](
        self, options: TranscribeLiveOptions[E, R], /
    ) -> Stream[SegmentUpdate, ai_error.AiError | E, R]: ...


class Service:
    """The ``TranscriptionModel`` service: transcription of recordings and
    of live audio. ``make`` builds it."""

    __slots__ = ("_transcribe", "_transcribe_live")

    def __init__(self, transcribe: Transcribe, transcribe_live: TranscribeLive | None) -> None:
        self._transcribe = transcribe
        self._transcribe_live = transcribe_live

    def transcribe(
        self, audio: Recording, *, language: str | None = None
    ) -> Effect[TranscribeResponse, ai_error.AiError]:
        """The transcript of ``audio``; ``language`` is the language spoken
        in it (ISO 639-1)."""
        options = TranscribeOptions(audio, language)
        return (
            fx.suspend(lambda: self._transcribe(options))
            .map(_response)
            .with_span("TranscriptionModel.transcribe")
        )

    def transcribe_live[E, R](
        self, audio: Stream[bytes, E, R], *, format: AudioFormat, language: str | None = None
    ) -> Stream[SegmentUpdate, ai_error.AiError | E, R]:
        """Segment updates for ``audio`` as it arrives (see
        ``transcribe_live``)."""
        require_stream(audio, "audio")
        live = self._transcribe_live
        if live is None:
            failed: Stream[SegmentUpdate, ai_error.AiError] = St.fail(
                ai_error.make(
                    module="TranscriptionModel",
                    method="transcribeLive",
                    reason=ai_error.InvalidUserInputError(
                        description="This transcription model does not support live transcription"
                    ),
                )
            )
            return failed
        options = TranscribeLiveOptions(audio, format, language)
        return St.suspend(lambda: live(options)).with_span("TranscriptionModel.transcribeLive")


class TranscriptionModel(Tag[Service], key="effect/ai/TranscriptionModel"):
    """The current transcription model."""


def _response(response: ProviderResponse) -> TranscribeResponse:
    return TranscribeResponse(
        text=response.text,
        usage=response.usage or TranscriptionUsage(),
        metadata={} if response.metadata is None else dict(response.metadata),
        language=response.language,
        duration=response.duration,
        segments=None if response.segments is None else tuple(response.segments),
    )


def make(
    *, transcribe: Transcribe, transcribe_live: TranscribeLive | None = None
) -> Effect[Service]:
    """The service over a provider's functions. Without ``transcribe_live``
    the service's live transcription fails with an
    ``InvalidUserInputError`` ``AiError``. A function that raises dies."""
    return fx.sync(lambda: Service(transcribe, transcribe_live))


def transcribe(
    audio: Recording, *, language: str | None = None
) -> Effect[TranscribeResponse, ai_error.AiError, TranscriptionModel]:
    """The transcript of ``audio`` from the current ``TranscriptionModel``."""
    return TranscriptionModel().flat_map(lambda model: model.transcribe(audio, language=language))


def transcribe_live[E, R](
    audio: Stream[bytes, E, R], *, format: AudioFormat, language: str | None = None
) -> Stream[SegmentUpdate, ai_error.AiError | E, R | TranscriptionModel]:
    """Segment updates for live ``audio`` from the current
    ``TranscriptionModel``.

    The session lasts as long as the returned stream: when ``audio`` ends
    the provider flushes, the last final updates arrive and the stream
    completes; interrupting it closes the session. The provider decides
    where segments begin and end. A dropped connection fails the stream
    (``transcribe_live_buffered`` reconnects), and a model that only
    transcribes recordings fails with an ``InvalidUserInputError``."""
    require_stream(audio, "audio")
    return St.unwrap(
        TranscriptionModel().map(
            lambda model: model.transcribe_live(audio, format=format, language=language)
        )
    )


# --- transcribe_live_buffered ------------------------------------------------------------


def _overflow_error(max_duration: D.Input) -> ai_error.AiError:
    shown = D.from_input_unsafe(max_duration).format()
    return ai_error.make(
        module="TranscriptionModel",
        method="transcribeLiveBuffered",
        reason=ai_error.UnknownError(
            description=f"Buffered audio exceeded the maximum duration of {shown}"
        ),
    )


class _Buffered:
    """The state of one ``transcribe_live_buffered`` stream. The buffer holds
    the bytes of the audio from ``buffer_start`` to ``received``, both
    offsets from the start of the stream."""

    def __init__(
        self,
        output: Queue[Any, Any],
        audio_format: AudioFormat,
        max_duration: D.Input,
        sliding: bool,
    ) -> None:
        self.output = output
        self.frame_size = audio_format.frame_size
        self.bytes_per_second = self.frame_size * audio_format.sample_rate
        seconds = D.to_seconds(max_duration)
        self.max_bytes = math.floor(seconds * audio_format.sample_rate) * self.frame_size
        self.max_duration = max_duration
        self.sliding = sliding
        self.buffer: list[bytes] = []
        self.buffer_start = 0
        self.received = 0
        self.ended = False
        self.session: Queue[bytes, Done] | None = None
        self.next_id = 0
        self.progressed = False
        # Provider segment ids of the current session with no final update
        # yet, mapped to the ids issued here.
        self.ids: dict[str, str] = {}

    def duration(self, size: int) -> Duration:
        return D.seconds(size / self.bytes_per_second)

    def drop_until(self, offset: int) -> None:
        """Drop whole frames only, so a replay never starts inside a sample,
        and never past the end of the buffer."""
        end = min(offset, self.received)
        target = end - end % self.frame_size
        count = 0
        while self.buffer_start < target:
            head = self.buffer[count]
            if self.buffer_start + len(head) <= target:
                count += 1
                self.buffer_start += len(head)
            else:
                self.buffer[count] = head[target - self.buffer_start :]
                self.buffer_start = target
        del self.buffer[:count]

    def push(self, chunk: bytes) -> Effect[object, ai_error.AiError]:
        overflow = self.received + len(chunk) - self.buffer_start - self.max_bytes
        if overflow > 0 and not self.sliding:
            return fx.fail(_overflow_error(self.max_duration))
        chunk = bytes(chunk)
        self.buffer.append(chunk)
        self.received += len(chunk)
        if overflow > 0:
            start = self.buffer_start
            self.drop_until(self.received - self.max_bytes + self.frame_size - 1)
            if self.buffer_start > start:
                self.output.offer_unsafe(AudioDiscarded(self.duration(self.buffer_start - start)))
        # Waits for the provider to take the chunk, so audio it is slow to
        # take is not held here outside the buffer.
        session = self.session
        return fx.void if session is None else session.offer(chunk)

    def audio_ended(self) -> None:
        self.ended = True
        if self.session is not None:
            self.session.end_unsafe()

    def update(self, update: SegmentUpdate, offset: Duration) -> None:
        # After the audio has ended a replay brings the same updates again.
        if not self.ended:
            self.progressed = True
        issued = self.ids.get(update.id)
        if issued is None:
            issued = str(self.next_id)
            self.next_id += 1
            self.ids[update.id] = issued
        if update.final:
            del self.ids[update.id]
            self.drop_until(self.received)
        self.output.offer_unsafe(
            SegmentUpdate(
                issued,
                update.text,
                update.final,
                None if update.start is None else update.start.sum(offset),
                None if update.end is None else update.end.sum(offset),
            )
        )

    def run_session(self, model: Service, options: _LiveSettings) -> Effect[None, ai_error.AiError]:
        @fx.gen
        def run():
            queue = yield from Queue[bytes, Done].bounded(1)
            replay = list(self.buffer)
            offset = self.duration(self.buffer_start)
            # Closes the segments the previous session left open.
            for issued in self.ids.values():
                self.output.offer_unsafe(SegmentUpdate(issued, "", True))
            self.ids.clear()
            if self.ended:
                queue.end_unsafe()
            self.session = queue

            def take_replay() -> Stream[bytes]:
                # Emptied once read, so the session does not hold the replay
                # for as long as it lives.
                taken = replay[:]
                replay.clear()
                return St.from_iterable(taken)

            audio: Stream[bytes] = St.suspend(take_replay).concat(St.from_queue(queue))

            def forget() -> None:
                self.session = None
                # Releases a chunk the session never took; it is still in the buffer.
                queue.shutdown_unsafe()

            yield from (
                model.transcribe_live(audio, format=options.format, language=options.language)
                .run_for_each(lambda update: fx.sync(lambda: self.update(update, offset)))
                .ensuring(fx.sync(forget))
            )

        return run


@dataclass(frozen=True)
class _LiveSettings:
    format: AudioFormat
    language: str | None


@overload
def transcribe_live_buffered[E, R](
    audio: Stream[bytes, E, R],
    *,
    format: AudioFormat,
    max_duration: D.Input,
    strategy: Literal["sliding"],
    schedule: Schedule[object, ai_error.AiError],
    language: str | None = None,
) -> Stream[SegmentUpdate | AudioDiscarded, ai_error.AiError | E, R | TranscriptionModel]: ...
@overload
def transcribe_live_buffered[E, R](
    audio: Stream[bytes, E, R],
    *,
    format: AudioFormat,
    max_duration: D.Input,
    strategy: Literal["error"],
    schedule: Schedule[object, ai_error.AiError],
    language: str | None = None,
) -> Stream[SegmentUpdate, ai_error.AiError | E, R | TranscriptionModel]: ...
def transcribe_live_buffered(
    audio: Stream[bytes, Any, Any],
    *,
    format: AudioFormat,
    max_duration: D.Input,
    strategy: Literal["sliding", "error"],
    schedule: Schedule[object, ai_error.AiError],
    language: str | None = None,
) -> Stream[Any, Any, Any]:
    """Live transcription that reconnects after a dropped connection and
    sends again the audio the transcript may not cover yet.

    Audio is buffered as it arrives, and the buffer is emptied each time a
    final segment arrives. When a session fails with a retryable
    ``AiError``, a new one opens after the next ``schedule`` delay and gets
    the buffer, then the audio that arrived meanwhile. The schedule starts
    over once a session produces an update while ``audio`` is still open;
    once ``audio`` has ended every new session is sent the same audio, so
    updates no longer start it over. When it is exhausted the stream fails
    with the last error.

    While a session is connected ``audio`` is pulled only as fast as the
    provider takes it; during an outage it is pulled freely. Segment ids are
    issued here, so they stay unique across sessions, and times stay
    relative to the start of ``audio``. A segment that was not final when
    its session failed gets a last update with empty text: its audio is sent
    again and comes back under a new id.

    When the buffer would pass ``max_duration``, ``"error"`` fails the
    stream with an ``AiError`` and ``"sliding"`` drops the oldest audio and
    emits an ``AudioDiscarded``. The replay starts where the last final
    segment arrived, not where its speech ended, and text is not
    de-duplicated. Silence fills the buffer too."""
    require_stream(audio, "audio")
    D.from_input_unsafe(max_duration)
    settings = _LiveSettings(format, language)

    def body(output: Queue[Any, Any]) -> Effect[object, Any, Any]:
        @fx.gen
        def run():
            model = yield from TranscriptionModel()
            state = _Buffered(output, format, max_duration, strategy == "sliding")

            def failed(cause: Cause[Any]) -> Effect[object]:
                return output.fail_cause(cause)

            def done(_: None) -> Effect[object]:
                return fx.sync(state.audio_ended)

            feed: Effect[object, Never, Any] = audio.run_for_each(state.push).match_cause_effect(
                on_failure=failed, on_success=done
            )
            yield from feed.fork_scoped()

            step = yield from _schedule.to_step_with_sleep(schedule)
            while True:
                state.progressed = False
                result = yield from state.run_session(model, settings).result()
                if isinstance(result, Ok):
                    break
                error = result.error
                if not error.is_retryable:
                    return (yield from fx.fail(error))
                if state.progressed:
                    step = yield from _schedule.to_step_with_sleep(schedule)
                yield from _pull.catch_done(step(error), _fail_with(error))
            yield from output.end()

        scoped: Effect[object, Any, Any] = run
        return scoped

    return St.callback(body)


def _fail_with(error: ai_error.AiError) -> Callable[[object], Effect[Never, ai_error.AiError]]:
    return lambda _: fx.fail(error)


__all__ = [
    "TRANSCRIPTION_USAGE",
    "AudioDiscarded",
    "AudioFormat",
    "Encoding",
    "ProviderResponse",
    "Recording",
    "Segment",
    "SegmentUpdate",
    "Service",
    "Transcribe",
    "TranscribeLive",
    "TranscribeLiveOptions",
    "TranscribeOptions",
    "TranscribeResponse",
    "TranscribeResponseMetadata",
    "TranscriptionModel",
    "TranscriptionUsage",
    "make",
    "transcribe",
    "transcribe_live",
    "transcribe_live_buffered",
]
