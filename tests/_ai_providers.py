"""Every AI provider, for a test of what they must all do with a request."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportPrivateUsage=false
from collections.abc import Callable
from typing import Any

from oracle import test_ai_openai_language_model as openai
from oracle import test_ai_openrouter_language_model as openrouter
from oracle import test_amazon_bedrock_language_model as bedrock
from oracle import test_anthropic_language_model as anthropic
from oracle import test_openai_compat_language_model as openai_compat
from oracle._ai_http import MockHttp

import pyfect as fx

type Provide = Callable[[fx.Effect[Any, Any, Any], MockHttp], fx.Effect[Any, Any, Any]]
"""Runs an effect with the provider's model, over the given HTTP client."""

PROVIDERS: dict[str, Provide] = {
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


def holds(value: object, wanted: object) -> bool:
    """Whether ``wanted`` is ``value`` or is somewhere in it (a request's JSON)."""
    if value == wanted:
        return True
    if isinstance(value, dict):
        return any(holds(item, wanted) for item in value.values())
    return isinstance(value, list) and any(holds(item, wanted) for item in value)
