import pyfect as fx
from pyfect import stream
from pyfect.ai import ai_error, transcription_model
from pyfect.ai.transcription_model import (
    AudioDiscarded,
    AudioFormat,
    ProviderResponse,
    Recording,
    SegmentUpdate,
    TranscribeLiveOptions,
    TranscribeOptions,
    TranscriptionModel,
)

PCM = AudioFormat("pcm16", sample_rate=16000, channels=1)


# A scripted provider. Its first live session drops with a retryable error.
def transcribe(options: TranscribeOptions) -> fx.Effect[ProviderResponse, ai_error.AiError]:
    return fx.succeed(ProviderResponse(text="hello world", language=options.language))


sessions: list[str] = []


def transcribe_live[E, R](options: TranscribeLiveOptions[E, R]):
    sessions.append("live")
    if len(sessions) == 1:
        dropped = ai_error.NetworkError(reason="TransportError", method="GET", url="wss://stt")
        return stream.fail(ai_error.make(module="Stt", method="live", reason=dropped))
    return stream.from_iterable(
        [
            SegmentUpdate(id="s", text="hello", final=False),
            SegmentUpdate(id="s", text="hello world", final=True),
        ]
    )


Scripted = fx.layer.effect(
    TranscriptionModel,
    transcription_model.make(transcribe=transcribe, transcribe_live=transcribe_live),
)


def show(update: SegmentUpdate | AudioDiscarded) -> fx.Effect[None]:
    if isinstance(update, AudioDiscarded):
        return fx.sync(lambda: print("discarded", update.duration))
    return fx.sync(
        lambda: print(update.id, repr(update.text), "(final)" if update.final else "(partial)")
    )


@fx.fn
def program():
    response = yield from transcription_model.transcribe(
        Recording(media_type="audio/wav", data=b"RIFF...."), language="en"
    )
    print(response.text, response.language)
    # Reconnects after the dropped session and sends the buffered audio again.
    audio = stream.make(b"\x00\x00" * 1600)
    yield from transcription_model.transcribe_live_buffered(
        audio,
        format=PCM,
        max_duration="30 seconds",
        strategy="sliding",
        schedule=fx.schedule.spaced("10 millis"),
    ).run_for_each(show)
    print("sessions:", len(sessions))


fx.run_main(program().pipe(fx.provide(Scripted)))
