"""Ports of Effect's ``ai/openrouter/test/OpenRouterTranscriptionModel.test.ts``.

Each docstring is the Effect test title; requests are answered by a mocked
``HttpClient``.
"""

from __future__ import annotations

from typing import Any

import pytest

import pyfect as fx
from pyfect import duration as D
from pyfect import layer as L
from pyfect import testing
from pyfect.ai import transcription_model as TM
from pyfect.ai.openrouter import client
from pyfect.ai.openrouter import transcription_model as OTM
from pyfect.ai.transcription_model import Recording
from pyfect.http.request import HttpClientRequest
from pyfect.http.url import parse as parse_url
from pyfect.redacted import make as redact

from ._ai_http import MockHttp, body_json, json_response

# Wire fixture, in the shape of OpenRouter's API reference.
STT_RESPONSE: dict[str, Any] = {
    "text": "Hello, how are you?",
    "language": "en",
    "duration": 2.1,
    "confidence": 0.94,
    "segments": [
        {
            "id": 0,
            "start": 0,
            "end": 1.9,
            "text": "Hello, how are you?",
            "speaker": 0,
            "speaker_label": "A",
        }
    ],
    "words": [
        {
            "word": "Hello,",
            "start": 0,
            "end": 0.4,
            "confidence": 0.98,
            "speaker": 0,
            "speaker_label": "A",
        },
        {
            "word": "how",
            "start": 0.6,
            "end": 0.8,
            "confidence": 0.97,
            "speaker": 0,
            "speaker_label": "A",
        },
    ],
    "usage": {"seconds": 2.1, "cost": 0.000508},
}


@fx.fn
def transcribe(audio: Recording, *, language: str | None = None, config: Any = None):
    requests: list[HttpClientRequest] = []

    def respond(request: HttpClientRequest) -> fx.Effect[Any, Any]:
        requests.append(request)
        return fx.succeed(json_response(request, STT_RESPONSE))

    response = yield from (
        TM.transcribe(audio, language=language)
        .pipe(fx.provide(OTM.layer(model="openai/whisper-large-v3", config=config)))
        .pipe(
            fx.provide(
                client.layer(api_key=redact("sk-test-key")).pipe(L.provide(MockHttp(respond).layer))
            )
        )
    )
    (request,) = requests
    return request.url, body_json(request), response


@pytest.mark.parametrize(
    ("media_type", "data", "extension"),
    [("audio/mpeg", bytes([1, 2, 3]), "mp3"), ("audio/webm;codecs=opus", "AQID", "webm")],
    ids=["audio/mpeg", "audio/webm;codecs=opus"],
)
@testing.effect
def test_posts_as_json_and_maps_the_response(media_type: str, data: str | bytes, extension: str):
    """posts $mediaType as JSON and maps the response"""
    url, body, response = yield from transcribe(
        Recording(media_type=media_type, data=data),
        language="en",
        config={"response_format": "verbose_json", "diarize": True},
    )

    assert url == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert body == {
        "model": "openai/whisper-large-v3",
        "response_format": "verbose_json",
        "diarize": True,
        "language": "en",
        "input_audio": {"data": "AQID", "format": extension},
    }

    assert response.text == STT_RESPONSE["text"]
    assert response.language == "en"
    assert response.duration == D.seconds(STT_RESPONSE["duration"])
    assert response.segments == (
        TM.Segment("Hello, how are you?", D.zero, D.seconds(STT_RESPONSE["segments"][0]["end"])),
    )
    assert response.usage.audio_duration == D.seconds(STT_RESPONSE["usage"]["seconds"])
    assert response.metadata["openrouter"] == {
        "cost": 0.000508,
        "confidence": 0.94,
        "segments": [
            {
                "id": 0,
                "start": 0,
                "end": 1.9,
                "text": "Hello, how are you?",
                "speaker": 0,
                "speaker_label": "A",
            }
        ],
        "words": STT_RESPONSE["words"],
    }


@testing.effect
def test_passes_a_url_on_for_the_provider_to_download():
    """passes a URL on for the provider to download"""
    _, body, _ = yield from transcribe(
        Recording(media_type="audio/wav", data=parse_url("https://example.com/meeting.wav"))
    )
    assert body["input_audio"] == {"url": "https://example.com/meeting.wav", "format": "wav"}
