"""pyfect's ``TranscriptionModel`` beyond Effect's tests: a provider function
that raises dies where it is called, an ``AudioFormat`` holds positive whole
numbers, and audio buffered for a replay is a copy of the chunk sent."""

from __future__ import annotations

from typing import Any, cast

import pytest

import pyfect as fx
from pyfect import layer as L
from pyfect import schedule, testing
from pyfect import stream as St
from pyfect.ai import ai_error as E
from pyfect.ai import transcription_model as TM
from pyfect.ai.transcription_model import AudioFormat, Recording, SegmentUpdate
from pyfect.exit import Failure
from pyfect.stream import Stream


def _raises(_: Any) -> Any:
    raise RuntimeError("provider bug")


@testing.effect
def test_a_raising_provider_dies():
    raising = L.effect(TM.TranscriptionModel, TM.make(transcribe=_raises, transcribe_live=_raises))
    recorded = (
        yield from TM.transcribe(Recording(media_type="audio/wav", data=b""))
        .exit()
        .pipe(fx.provide(raising))
    )
    live = yield from (
        TM.transcribe_live(St.empty, format=AudioFormat("mulaw", sample_rate=8000, channels=1))
        .run_drain()
        .exit()
        .pipe(fx.provide(raising))
    )
    for exit in (recorded, live):
        assert isinstance(exit, Failure)
        assert exit.cause.has_dies


@pytest.mark.parametrize("value", [0, -1, 1.5, True])
def test_audio_format_takes_positive_ints(value: Any) -> None:
    with pytest.raises(ValueError, match="positive int"):
        AudioFormat("pcm16", sample_rate=value, channels=1)
    with pytest.raises(ValueError, match="positive int"):
        AudioFormat("pcm16", sample_rate=24000, channels=value)


@testing.effect
def test_a_replay_sends_the_bytes_as_they_were_sent():
    """A bytearray changed after it was sent does not change the replay."""
    sessions: list[bytes] = []
    chunk = bytearray(b"\x01\x02")
    dropped = E.make(
        module="Fake",
        method="transcribeLive",
        reason=E.NetworkError(reason="TransportError", method="GET", url="wss://fake"),
    )

    def live[E2, R2](
        options: TM.TranscribeLiveOptions[E2, R2],
    ) -> Stream[SegmentUpdate, E.AiError | E2, R2]:
        first = not sessions
        sessions.append(b"")
        index = len(sessions) - 1

        def take(data: bytes) -> fx.Effect[None, E.AiError]:
            sessions[index] += data
            if first:
                chunk[0] = 9
                return fx.fail(dropped)
            return fx.void

        return options.audio.run_for_each(take).pipe(St.from_effect_drain)

    layer = L.effect(TM.TranscriptionModel, TM.make(transcribe=_raises, transcribe_live=live))
    yield from (
        TM.transcribe_live_buffered(
            St.make(cast("bytes", chunk)),
            format=AudioFormat("mulaw", sample_rate=1, channels=1),
            max_duration="1 minute",
            strategy="error",
            schedule=schedule.recurs(1),
        )
        .run_drain()
        .pipe(fx.provide(layer))
    )
    assert sessions == [b"\x01\x02", b"\x01\x02"]
