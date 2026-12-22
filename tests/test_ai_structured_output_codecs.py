"""``generate_object`` decodes a response with the codec whose JSON Schema the request sent.

A provider picks that codec twice, for the request it builds and for the ``LanguageModel`` it
makes; OpenRouter sent the schema of the model's family and decoded with OpenAI's codec
(Effect-TS/effect#11973, whose new ``OpenRouterLanguageModel.test.ts`` titles two docstrings
name)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false
import json
from collections.abc import Callable
from typing import Any, Literal, TypedDict

import pytest
from oracle import test_ai_openai_language_model as openai
from oracle import test_ai_openrouter_language_model as openrouter
from oracle import test_amazon_bedrock_language_model as bedrock
from oracle import test_anthropic_language_model as anthropic
from oracle import test_openai_compat_language_model as openai_compat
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


type _Provide = Callable[[fx.Effect[Any, Any, Any], MockHttp], fx.Effect[Any, Any, Any]]

_PROVIDERS: dict[str, _Provide] = {
    "openai": openai._provided,
    "openai-compat": openai_compat._provided,
    "anthropic": anthropic._provided,
    "bedrock": bedrock._provided,
    "openrouter, an OpenAI model": lambda effect, http: openrouter._provided(
        effect, http, openrouter.GPT
    ),
    "openrouter, an Anthropic model": lambda effect, http: openrouter._provided(
        effect, http, openrouter.CLAUDE
    ),
    "openrouter, another model": lambda effect, http: openrouter._provided(
        effect, http, openrouter.GEMINI
    ),
}


def _holds(value: object, wanted: object) -> bool:
    if value == wanted:
        return True
    if isinstance(value, dict):
        return any(_holds(item, wanted) for item in value.values())
    return isinstance(value, list) and any(_holds(item, wanted) for item in value)


@pytest.mark.parametrize("provide", _PROVIDERS.values(), ids=_PROVIDERS.keys())
@testing.effect
def test_every_provider_sends_the_schema_its_codec_decodes(provide: _Provide):
    http = mock_json({})

    @fx.fn
    def run():
        model = yield from lm.LanguageModel()
        # Only the request matters: the empty answer is no provider's.
        yield from lm.generate_object("Return a tuple", schema=_Items).exit()
        return model.codec_transformer(_Items)[1]

    decoded = yield from provide(run(), http)

    assert _holds(http.bodies[0], json.loads(json.dumps(decoded)))
