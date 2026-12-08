"""Effect's AI modules new in 4.2: ``effect/ai``'s ``TranscriptionModel``
and the OpenAI and OpenRouter transcription models. The older AI modules
are checked by their ported tests, not by a map yet."""

from api_coverage import Cluster, Module

ISINSTANCE = "`TypeId` symbols and `is*` guards"

CLUSTER = Cluster(
    "ai",
    "AI transcription models",
    (
        Module(
            "TranscriptionModel",
            "effect/src/ai/TranscriptionModel.ts",
            ("pyfect.ai.transcription_model",),
            pythonic={"TypeId": (ISINSTANCE, "`isinstance(model, transcription_model.Service)`")},
        ),
        Module(
            "OpenAiTranscriptionModel",
            "ai/openai/src/OpenAiTranscriptionModel.ts",
            ("pyfect.ai.openai.transcription_model",),
        ),
        Module(
            "OpenRouterTranscriptionModel",
            "ai/openrouter/src/OpenRouterTranscriptionModel.ts",
            ("pyfect.ai.openrouter.transcription_model",),
        ),
    ),
)
