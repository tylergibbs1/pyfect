"""OpenRouter as a ``TranscriptionModel`` for recordings (Effect's
``OpenRouterTranscriptionModel``). OpenRouter has no live transcription, so
``transcribe_live`` fails with an ``InvalidUserInputError`` ``AiError``::

    program.pipe(fx.provide(transcription_model.model("openai/whisper-large-v3").layer))

``Config`` holds the request's other fields (``response_format``,
``diarize``, ``provider`` routing, ...); a provided ``Config`` overrides the
model's per request.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal, Never, TypedDict, cast

from pyfect import duration as D
from pyfect import layer as L
from pyfect._core import Effect
from pyfect._url import Url
from pyfect.ai import _provider as P
from pyfect.ai import model as M
from pyfect.ai import transcription_model as TM
from pyfect.ai.ai_error import AiError
from pyfect.ai.openrouter.client import OpenRouterClient
from pyfect.ai.openrouter.client import Service as ClientService
from pyfect.ai.openrouter.generated import types as GT
from pyfect.context import Tag
from pyfect.encoding import base64


class ConfigService(TypedDict, total=False):
    """The transcription request's fields but ``model`` and ``input_audio``."""

    diarize: bool
    keyterms: list[str]
    language: str
    provider: GT.STTRequest__provider
    response_format: Literal["json", "verbose_json"]
    session_id: str
    temperature: float
    timestamp_granularities: list[GT.STTTimestampGranularity]
    trace: GT.TraceConfig
    user: str


class Config(Tag[ConfigService], key="@effect/ai-openrouter/OpenRouterTranscriptionModel/Config"):
    """Per-request overrides of the model's options."""


class OpenRouterMetadata(TypedDict, total=False):
    """What ``TranscribeResponse.metadata["openrouter"]`` holds: the credits
    charged, the transcript's and the language's confidence (0 to 1), and
    the segments (without ``seek``, ``temperature`` and ``tokens``) and
    words as OpenRouter returned them, with speaker labels when
    diarized."""

    cost: float
    confidence: float
    languageConfidence: float
    segments: list[dict[str, Any]]
    words: list[dict[str, Any]]


_FORMATS = {
    "audio/mpeg": "mp3",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
}

_EXTENSION = re.compile(r"\.([a-zA-Z0-9]+)\Z")
_SEGMENT_WIRE_ONLY = frozenset({"seek", "temperature", "tokens"})


def _audio_format(audio: TM.Recording) -> str:
    """The extension of ``file_name``, else the format ``media_type`` names."""
    found = None if audio.file_name is None else _EXTENSION.search(audio.file_name)
    if found is not None:
        return found.group(1).lower()
    # Media types can carry parameters, as in `audio/webm;codecs=opus`.
    media_type = audio.media_type.split(";", 1)[0].strip()
    return _FORMATS.get(media_type) or media_type[media_type.find("/") + 1 :]


def _input_audio(audio: TM.Recording) -> GT.STTInputAudio:
    format = _audio_format(audio)
    data = audio.data
    if isinstance(data, Url):
        return cast("GT.STTInputAudio", {"url": data.href, "format": format})
    encoded = data if isinstance(data, str) else base64.encode(data)
    return cast("GT.STTInputAudio", {"data": encoded, "format": format})


def _metadata(response: GT.STTResponse) -> OpenRouterMetadata:
    metadata: OpenRouterMetadata = {}
    usage = response.get("usage") or {}
    if "cost" in usage:
        metadata["cost"] = usage["cost"]
    if "confidence" in response:
        metadata["confidence"] = response["confidence"]
    if "language_confidence" in response:
        metadata["languageConfidence"] = response["language_confidence"]
    if "segments" in response:
        metadata["segments"] = [
            {k: v for k, v in segment.items() if k not in _SEGMENT_WIRE_ONLY}
            for segment in response["segments"]
        ]
    if "words" in response:
        metadata["words"] = [dict(word) for word in response["words"]]
    return metadata


def _seconds(value: float | None) -> D.Duration | None:
    return None if value is None else D.seconds(value)


def _provider_response(response: GT.STTResponse) -> TM.ProviderResponse:
    usage = response.get("usage") or {}
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    segments = response.get("segments")
    return TM.ProviderResponse(
        text=response["text"],
        language=response.get("language"),
        duration=_seconds(response.get("duration")),
        segments=None
        if segments is None
        else [TM.Segment(s["text"], D.seconds(s["start"]), D.seconds(s["end"])) for s in segments],
        usage=TM.TranscriptionUsage(
            input_tokens=None if input_tokens is None else int(input_tokens),
            output_tokens=None if output_tokens is None else int(output_tokens),
            audio_duration=_seconds(usage.get("seconds")),
        ),
        metadata=cast("TM.TranscribeResponseMetadata", {"openrouter": _metadata(response)}),
    )


def make(
    *, model: str, config: ConfigService | None = None
) -> Effect[TM.Service, Never, OpenRouterClient]:
    """A ``TranscriptionModel`` for recordings. Bytes and base64 strings are
    sent inline; a ``Url`` is passed on for the upstream provider to
    download, which only some providers support. The audio format sent is
    the extension of ``Recording.file_name``, or the one ``media_type``
    names when there is none."""

    def build(client: ClientService) -> Effect[TM.Service]:
        def transcribe(options: TM.TranscribeOptions) -> Effect[TM.ProviderResponse, AiError]:
            def send(current: Mapping[str, Any]) -> Effect[TM.ProviderResponse, AiError]:
                language = {} if options.language is None else {"language": options.language}
                request = cast(
                    "GT.STTRequest",
                    {
                        **current,
                        **language,
                        "model": model,
                        "input_audio": _input_audio(options.audio),
                    },
                )
                return client.create_transcription(request).map(_provider_response)

            return P.current_config(Config, config).flat_map(send)

        return TM.make(transcribe=transcribe)

    return OpenRouterClient().flat_map(build)


def layer(
    *, model: str, config: ConfigService | None = None
) -> L.Layer[TM.TranscriptionModel, Never, OpenRouterClient]:
    """``TranscriptionModel`` over the ``OpenRouterClient`` (see ``make``)."""
    return L.effect(TM.TranscriptionModel, make(model=model, config=config))


def model(
    model: str, config: ConfigService | None = None
) -> M.Model[TM.TranscriptionModel, OpenRouterClient]:
    """The transcription model as a ``Model`` (provider ``"openrouter"``)."""
    return M.make("openrouter", model, layer(model=model, config=config))


def with_config_override(overrides: ConfigService) -> P.WithConfigOverride[ConfigService]:
    """Run an effect with ``overrides`` merged over the current ``Config``.
    Use with ``.pipe``."""
    return P.WithConfigOverride(Config, overrides)


__all__ = [
    "Config",
    "ConfigService",
    "OpenRouterMetadata",
    "layer",
    "make",
    "model",
    "with_config_override",
]
