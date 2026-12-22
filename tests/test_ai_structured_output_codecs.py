"""``generate_object`` decodes a response with the codec whose JSON Schema the request sent.

A provider picks that codec twice, for the request it builds and for the ``LanguageModel`` it
makes; OpenRouter sent the schema of the model's family and decoded with OpenAI's codec
(Effect-TS/effect#11973, whose new ``OpenRouterLanguageModel.test.ts`` titles two docstrings
name)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportPrivateUsage=false
import json
from typing import Any, Literal, TypedDict

import pytest
from _ai_providers import PROVIDERS, Provide, holds
from oracle import test_ai_openrouter_language_model as openrouter
from oracle._ai_http import MockHttp, mock_json

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.ai import language_model as lm


class Items(TypedDict):
    items: tuple[str, float]


class Circle(TypedDict):
    kind: Literal["circle"]
    radius: float


class Square(TypedDict):
    kind: Literal["square"]
    side: float


_Items = S.Struct(Items)
_Shape = S.Union(S.Struct(Circle), S.Struct(Square))


def _openrouter(value: object, model: str) -> MockHttp:
    message = {"role": "assistant", "content": json.dumps(value)}
    return openrouter.mock(
        model=model, choices=[{"finish_reason": "stop", "index": 0, "message": message}]
    )


def _sent_schema(http: MockHttp) -> Any:
    return http.bodies[0]["response_format"]["json_schema"]["schema"]


@testing.effect
def test_openrouter_requests_and_decodes_tuples_as_arrays_for_gemini():
    """OpenRouterLanguageModel / generateObject requests and decodes tuples as arrays for Gemini"""
    http = _openrouter({"items": ["x", 1]}, openrouter.GEMINI)
    generated = lm.generate_object("Return a tuple", schema=_Items)
    response = yield from openrouter._provided(generated, http, openrouter.GEMINI)
    assert _sent_schema(http)["properties"]["items"]["type"] == "array"
    assert response.value == {"items": ("x", 1)}


@testing.effect
def test_openrouter_requests_and_decodes_root_unions_for_anthropic():
    """OpenRouterLanguageModel / generateObject requests and decodes root unions for Anthropic"""
    http = _openrouter({"kind": "square", "side": 2}, openrouter.CLAUDE)
    generated = lm.generate_object("Return a shape", schema=_Shape)
    response = yield from openrouter._provided(generated, http, openrouter.CLAUDE)
    assert len(_sent_schema(http)["anyOf"]) == 2
    assert response.value == {"kind": "square", "side": 2}


@pytest.mark.parametrize("provide", PROVIDERS.values(), ids=PROVIDERS.keys())
@testing.effect
def test_every_provider_sends_the_schema_its_codec_decodes(provide: Provide):
    http = mock_json({})

    @fx.fn
    def run():
        model = yield from lm.LanguageModel()
        # Only the request matters: the empty answer is no provider's.
        yield from lm.generate_object("Return a tuple", schema=_Items).exit()
        return model.codec_transformer(_Items)[1]

    decoded = yield from provide(run(), http)

    assert holds(http.bodies[0], json.loads(json.dumps(decoded)))
