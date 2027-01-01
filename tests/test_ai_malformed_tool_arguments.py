"""A tool call whose arguments are not valid JSON, in every AI provider. With deferred validation
the call's parameters are the text the model wrote, and the call can be sent back; without it, or
for a call the provider ran, the response fails (Effect-TS/effect#12153, whose stream tests are
ported in each provider's ``tests/oracle`` file)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportPrivateUsage=false
import json
from typing import Any

import pytest
from _ai_providers import PROVIDERS, Provide, holds
from oracle import test_ai_openai_language_model as openai
from oracle import test_ai_openrouter_language_model as openrouter
from oracle import test_anthropic_language_model as anthropic
from oracle import test_openai_compat_language_model as openai_compat
from oracle._ai_http import MockHttp, mock_json, mock_sse

from pyfect import testing
from pyfect.ai import ai_error as E
from pyfect.ai import language_model as lm
from pyfect.ai import prompt as Pr
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K
from pyfect.ai.anthropic import tool as AT

_MALFORMED = '{q: "effect"}'
_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"q": {"type": "string"}},
    "required": ["q"],
}
_Lookup = K.make(T.dynamic("lookup", parameters=_PARAMETERS))


@pytest.mark.parametrize("provide", PROVIDERS.values(), ids=PROVIDERS.keys())
@testing.effect
def test_every_provider_sends_malformed_arguments_back_in_an_object(provide: Provide):
    http = mock_json({})
    prompt = Pr.make(
        [
            Pr.UserMessage([Pr.TextPart("Look up effect")]),
            Pr.AssistantMessage([Pr.ToolCallPart("call_1", "lookup", _MALFORMED)]),
            Pr.ToolMessage([Pr.ToolResultPart("call_1", "lookup", True, "not JSON")]),
        ]
    )
    # Only the request matters: the empty answer is no provider's.
    yield from provide(
        lm.generate_text(prompt, toolkit=_Lookup, disable_tool_call_resolution=True).exit(), http
    )
    wrapped = {"INVALID_JSON": _MALFORMED}
    as_text = json.dumps(wrapped, separators=(",", ":"))
    assert [holds(body, wrapped) or holds(body, as_text) for body in http.bodies] == [True]


def _function_call() -> dict[str, Any]:
    function = {"name": "lookup", "arguments": _MALFORMED}
    return {"id": "call_1", "type": "function", "function": function}


_RESPONSES: dict[str, MockHttp] = {
    "openai": openai._mock(output=[openai.function_call("lookup", {}, arguments=_MALFORMED)]),
    "openai-compat": mock_json(
        openai_compat.completion(
            {"content": None, "tool_calls": [_function_call()]}, finish_reason="tool_calls"
        )
    ),
    "openrouter, another model": openrouter._tool_calls_response(_function_call()),
}
"""A whole response with the call. Anthropic's and Bedrock's hold parsed arguments."""


@pytest.mark.parametrize("provider", _RESPONSES)
@testing.effect
def test_a_response_keeps_malformed_arguments_with_deferred_validation(provider: str):
    response = yield from PROVIDERS[provider](
        lm.generate_text(
            "Look up effect",
            toolkit=_Lookup,
            disable_tool_call_resolution=True,
            tool_call_validation="deferred",
        ),
        _RESPONSES[provider],
    )
    assert [(call.name, call.params) for call in response.tool_calls] == [("lookup", _MALFORMED)]
    assert response.finish_reason == "tool-calls"


@pytest.mark.parametrize("provider", _RESPONSES)
@testing.effect
def test_a_response_with_malformed_arguments_fails_without_deferred_validation(provider: str):
    error = yield from PROVIDERS[provider](
        lm.generate_text(
            "Look up effect", toolkit=_Lookup, disable_tool_call_resolution=True
        ).flip(),
        _RESPONSES[provider],
    )
    assert isinstance(error, E.AiError)
    assert isinstance(error.reason, E.ToolParameterValidationError)


@testing.effect
def test_malformed_arguments_of_a_call_the_provider_ran_fail_with_deferred_validation():
    block = {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {}}
    error = yield from anthropic._provided(
        lm.stream_text(
            "Search for effect",
            toolkit=K.make(AT.WebSearch_20250305({})),
            disable_tool_call_resolution=True,
            tool_call_validation="deferred",
        )
        .run_drain()
        .flip(),
        mock_sse(anthropic._tool_events(block, _MALFORMED)),
    )
    assert isinstance(error, E.AiError)
    assert isinstance(error.reason, E.ToolParameterValidationError)
