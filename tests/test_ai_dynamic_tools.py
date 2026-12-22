"""A dynamic tool (one of ``McpClient.toolkit``'s) goes to the model with the JSON Schema it was
made with. Bedrock refused it as provider-defined tools are (Effect-TS/effect#11981, whose new
``AmazonBedrockLanguageModel.test.ts`` titles two docstrings name)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportPrivateUsage=false
from typing import Any

import pytest
from _ai_providers import PROVIDERS, Provide, holds
from oracle import test_amazon_bedrock_language_model as bedrock
from oracle._ai_http import mock_json

from pyfect import testing
from pyfect.ai import ai_error as E
from pyfect.ai import language_model as lm
from pyfect.ai import tool as T
from pyfect.ai import toolkit as K

_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"q": {"type": "string"}},
    "required": ["q"],
}
_Lookup = K.make(T.dynamic("lookup", parameters=_PARAMETERS))


@testing.effect
def test_bedrock_sends_a_dynamic_tool_with_its_json_schema():
    """AmazonBedrockLanguageModel / sends a dynamic tool with its supplied JSON schema"""
    http = bedrock._replying(bedrock.converse_response([{"text": "Hi"}]))
    yield from bedrock._provided(
        lm.generate_text("Look up effect", toolkit=_Lookup, disable_tool_call_resolution=True), http
    )
    spec = bedrock.body_json(http.requests[0])["toolConfig"]["tools"][0]["toolSpec"]
    assert (spec["name"], spec["inputSchema"]["json"]) == ("lookup", _PARAMETERS)


@testing.effect
def test_bedrock_rejects_provider_defined_tools():
    """AmazonBedrockLanguageModel / rejects provider-defined tools"""
    http = bedrock._replying(bedrock.converse_response([{"text": "Hi"}]))
    search = T.provider_defined(
        id="test.web_search", custom_name="WebSearch", provider_name="web_search"
    )()
    error = yield from bedrock._provided(
        lm.generate_text(
            "Search for effect", toolkit=K.make(search), disable_tool_call_resolution=True
        ).flip(),
        http,
    )
    assert isinstance(error.reason, E.InvalidUserInputError)
    assert http.requests == []


@pytest.mark.parametrize("provide", PROVIDERS.values(), ids=PROVIDERS.keys())
@testing.effect
def test_every_provider_sends_a_dynamic_tool(provide: Provide):
    http = mock_json({})
    # Only the request matters: the empty answer is no provider's.
    yield from provide(
        lm.generate_text(
            "Look up effect", toolkit=_Lookup, disable_tool_call_resolution=True
        ).exit(),
        http,
    )
    assert [holds(body, _PARAMETERS) for body in http.bodies] == [True]
