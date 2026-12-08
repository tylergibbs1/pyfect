"""Ports of Effect's ``effect/test/ai/TranscriptionModel.test.ts``.

Each test's docstring is the Effect test title (with its ``describe``). Audio
chunks are ``bytes``; the scripted fake records each session's bytes as
ints, as Effect's records ``Uint8Array`` elements.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pyfect as fx
from pyfect import duration as D
from pyfect import layer as L
from pyfect import schedule, testing
from pyfect import stream as St
from pyfect.ai import ai_error as E
from pyfect.ai import transcription_model as TM
from pyfect.ai.ai_error import AiError
from pyfect.ai.transcription_model import (
    AudioDiscarded,
    AudioFormat,
    ProviderResponse,
    Recording,
    SegmentUpdate,
    TranscribeLiveOptions,
)
from pyfect.deferred import Deferred
from pyfect.errors import Done
from pyfect.queue import Queue
from pyfect.stream import Stream

FORMAT = AudioFormat("mulaw", sample_rate=1, channels=1)

DROPPED = E.make(
    module="Fake",
    method="transcribeLive",
    reason=E.NetworkError(reason="TransportError", method="GET", url="wss://fake"),
)


def update(
    id: str, text: str, final: bool, times: tuple[D.Duration, D.Duration] | None = None
) -> SegmentUpdate:
    if times is None:
        return SegmentUpdate(id, text, final)
    return SegmentUpdate(id, text, final, times[0], times[1])


type Script = Callable[[int, bytes], fx.Effect[Sequence[SegmentUpdate], AiError]]


def _hello(_: TM.TranscribeOptions) -> fx.Effect[ProviderResponse, AiError]:
    return fx.succeed(ProviderResponse("hello"))


class Fake:
    """A provider whose sessions answer each audio chunk with scripted updates."""

    def __init__(self, script: Script) -> None:
        self.sessions: list[list[int]] = []
        self.script = script
        self.layer = L.effect(
            TM.TranscriptionModel,
            TM.make(transcribe=_hello, transcribe_live=self.transcribe_live),
        )

    def transcribe_live[E2, R2](
        self, options: TranscribeLiveOptions[E2, R2]
    ) -> Stream[SegmentUpdate, AiError | E2, R2]:
        session = len(self.sessions)
        self.sessions.append([])

        def answer(chunk: bytes) -> fx.Effect[Sequence[SegmentUpdate], AiError]:
            self.sessions[session].extend(chunk)
            return self.script(session, chunk)

        return options.audio.map_effect(answer).flatten_iterable()


def _no_updates(_: int, __: bytes) -> fx.Effect[Sequence[SegmentUpdate], AiError]:
    return fx.succeed(())


@testing.effect
def test_transcribe_defaults_usage_and_metadata():
    """TranscriptionModel / transcribe defaults usage and metadata"""
    response = yield from TM.transcribe(Recording(media_type="audio/wav", data=b"\x01")).pipe(
        fx.provide(Fake(_no_updates).layer)
    )
    assert response.text == "hello"
    assert response.usage.audio_duration is None
    assert response.metadata == {}


@testing.effect
def test_transcribe_live_fails_when_only_recordings():
    """TranscriptionModel / transcribeLive fails when the provider only transcribes recordings"""
    recordings_only = L.effect(TM.TranscriptionModel, TM.make(transcribe=_hello))
    error = yield from (
        TM.transcribe_live(St.empty, format=FORMAT)
        .run_drain()
        .flip()
        .pipe(fx.provide(recordings_only))
    )
    assert isinstance(error.reason, E.InvalidUserInputError)


@testing.effect
def test_resends_the_audio_received_since_the_last_final_segment():
    """TranscriptionModel / transcribeLiveBuffered / resends the audio received since the last
    final segment"""

    def script(session: int, chunk: bytes) -> fx.Effect[Sequence[SegmentUpdate], AiError]:
        if session == 0:
            match chunk[0]:
                case 1:
                    return fx.succeed([update("a", "one", True)])
                case 3:
                    return fx.succeed([update("b", "tw", False)])
                case _:
                    return fx.fail(DROPPED)
        return fx.succeed([update("a", f"chunk {chunk[0]}", True, (D.zero, D.seconds(2)))])

    fake = Fake(script)

    @fx.gen
    def program():
        audio = yield from Queue[bytes, Done].unbounded()
        output = yield from TM.transcribe_live_buffered(
            St.from_queue(audio),
            format=FORMAT,
            max_duration="1 minute",
            strategy="error",
            schedule=schedule.recurs(1),
        ).to_queue(capacity="unbounded")

        yield from audio.offer(bytes([1, 2]))
        assert (yield from output.take()) == update("0", "one", True)

        yield from audio.offer(bytes([3, 4]))
        assert (yield from output.take()) == update("1", "tw", False)

        yield from audio.offer(bytes([5, 6]))
        yield from audio.end()
        assert (yield from output.take_n(3)) == [
            # The segment that never became final is cleared before its audio is replayed.
            update("1", "", True),
            update("2", "chunk 3", True, (D.seconds(2), D.seconds(4))),
            update("3", "chunk 5", True, (D.seconds(2), D.seconds(4))),
        ]
        assert fake.sessions == [[1, 2, 3, 4, 5, 6], [3, 4, 5, 6]]
        assert isinstance((yield from output.take().flip()), Done)

    return program.pipe(fx.provide(fake.layer))


@testing.effect
def test_sliding_keeps_a_trailing_partial_frame():
    """TranscriptionModel / transcribeLiveBuffered / sliding keeps a trailing partial frame when
    the buffer holds less than one frame"""

    def script(session: int, _: bytes) -> fx.Effect[Sequence[SegmentUpdate], AiError]:
        return fx.fail(DROPPED) if session == 0 else fx.succeed(())

    fake = Fake(script)
    output = yield from (
        TM.transcribe_live_buffered(
            St.make(bytes([1, 2, 3])),
            format=AudioFormat("pcm16", sample_rate=1, channels=1),
            max_duration=D.zero,
            strategy="sliding",
            schedule=schedule.recurs(1),
        )
        .run_collect()
        .pipe(fx.provide(fake.layer))
    )
    assert output == [AudioDiscarded(D.seconds(1))]
    assert fake.sessions[1] == [3]


@testing.effect
def test_waits_for_a_provider_that_has_stopped_taking_audio():
    """TranscriptionModel / transcribeLiveBuffered / waits for a provider that has stopped taking
    audio"""
    stalled = yield from Deferred[None].make()

    def script(_: int, chunk: bytes) -> fx.Effect[Sequence[SegmentUpdate], AiError]:
        return stalled.wait().as_(()) if chunk[0] == 1 else fx.succeed(())

    fake = Fake(script)
    pulled = 0

    def pull() -> bytes:
        nonlocal pulled
        pulled += 1
        return bytes([pulled])

    fiber = yield from (
        TM.transcribe_live_buffered(
            St.from_effect_repeat(fx.sync(pull)).take(100),
            format=FORMAT,
            max_duration="2 seconds",
            strategy="sliding",
            schedule=schedule.recurs(1),
        )
        .run_drain()
        .pipe(fx.provide(fake.layer))
        .fork()
    )

    yield from testing.adjust("0 millis")
    assert pulled < 10

    yield from stalled.succeed(None)
    yield from fiber.join()
    assert fake.sessions == [list(range(1, 101))]


@testing.effect
def test_error_fails_when_the_buffer_is_full():
    """TranscriptionModel / transcribeLiveBuffered / error fails when the buffer is full"""
    fake = Fake(_no_updates)
    error = yield from (
        TM.transcribe_live_buffered(
            St.make(bytes([1, 2]), bytes([3])),
            format=FORMAT,
            max_duration="2 seconds",
            strategy="error",
            schedule=schedule.recurs(1),
        )
        .run_drain()
        .flip()
        .pipe(fx.provide(fake.layer))
    )
    assert error.method == "transcribeLiveBuffered"


@testing.effect
def test_does_not_restore_the_reconnect_budget_once_the_audio_has_ended():
    """TranscriptionModel / transcribeLiveBuffered / does not restore the reconnect budget once
    the audio has ended"""
    sessions = 0

    # Each session takes all the audio, reports a partial segment, then times out.
    def live[E2, R2](
        options: TranscribeLiveOptions[E2, R2],
    ) -> Stream[SegmentUpdate, AiError | E2, R2]:
        nonlocal sessions
        failure = (
            DROPPED
            if sessions == 0
            else E.make(module=DROPPED.module, method="retry", reason=DROPPED.reason)
        )
        sessions += 1
        failing: fx.Effect[Any, AiError] = fx.fail(failure).delay("1 second")
        return (
            options.audio.drain()
            .concat(St.make(update("a", "partial", False)))
            .concat(St.from_effect(failing))
        )

    layer = L.effect(TM.TranscriptionModel, TM.make(transcribe=_hello, transcribe_live=live))

    fiber = yield from (
        TM.transcribe_live_buffered(
            St.make(bytes([1])),
            format=FORMAT,
            max_duration="1 minute",
            strategy="error",
            schedule=schedule.recurs(1),
        )
        .run_drain()
        .flip()
        .pipe(fx.provide(layer))
        .fork()
    )

    yield from testing.adjust("0 millis")
    yield from testing.adjust("2 seconds")
    assert sessions == 2
    assert fiber.poll_unsafe() is not None
    assert (yield from fiber.join()).method == "retry"
