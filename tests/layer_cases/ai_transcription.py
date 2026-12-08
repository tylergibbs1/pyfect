"""Reuse cases for the transcription models (``pyfect.ai.openai`` and
``pyfect.ai.openrouter``), each transcribing a recording against a fake
``HttpClient``, and for MCP tool sources."""

# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from oracle import _ai_http

import pyfect as fx
from layer_cases._case import AnyEffect, AnyLayer, Case
from pyfect import layer as L
from pyfect.ai import mcp_server as M
from pyfect.ai import transcription_model as TM
from pyfect.ai.openai import client as openai_client
from pyfect.ai.openai import transcription_model as openai_tm
from pyfect.ai.openrouter import client as openrouter_client
from pyfect.ai.openrouter import transcription_model as openrouter_tm
from pyfect.http.client import layer_test as http_layer_test
from pyfect.http.request import HttpClientRequest
from pyfect.redacted import make as redact
from pyfect.socket import WebSocketConstructor

_TEXT = "Hello there"


def _client(make: Callable[[], AnyLayer]) -> Callable[[], AnyLayer]:
    def respond(request: HttpClientRequest) -> AnyEffect:
        return fx.succeed(_ai_http.json_response(request, {"text": _TEXT}))

    return lambda: make().pipe(L.provide(http_layer_test(respond)))


_openai = _client(lambda: openai_client.layer(api_key=redact("sk-test")))
_openrouter = _client(lambda: openrouter_client.layer(api_key=redact("or-test")))


def _transcribes() -> AnyEffect:
    def check(response: TM.TranscribeResponse) -> AnyEffect:
        return fx.void if response.text == _TEXT else fx.die(AssertionError(response.text))

    recording = TM.Recording(media_type="audio/wav", data=b"\x01\x02")
    return TM.transcribe(recording).flat_map(check)


def _no_socket(*_: Any) -> Any:
    raise AssertionError("the layer opens no WebSocket until audio is transcribed live")


def _realtime_needs() -> AnyLayer:
    return L.merge(_openai(), L.succeed(WebSocketConstructor, _no_socket))


def _lists_the_source() -> AnyEffect:
    def check(server: M.McpServerService) -> AnyEffect:
        tools = server.has_registrations.tools
        return fx.void if tools else fx.die(AssertionError("no tool source registered"))

    return M.McpServer().flat_map(check)


CASES: dict[str, Case] = {
    "pyfect.ai.openai.transcription_model.layer": Case(
        layer=lambda: openai_tm.layer(model="whisper-1"), needs=_openai, use=_transcribes
    ),
    "pyfect.ai.openai.transcription_model.layer_realtime": Case(
        layer=lambda: openai_tm.layer_realtime(model="gpt-4o-transcribe"), needs=_realtime_needs
    ),
    "pyfect.ai.openrouter.transcription_model.layer": Case(
        layer=lambda: openrouter_tm.layer(model="openai/whisper-large-v3"),
        needs=_openrouter,
        use=_transcribes,
    ),
    "pyfect.ai.mcp_server.tool_source": Case(
        layer=lambda: M.tool_source(
            list=fx.succeed([]), call=lambda _, __: fx.die(AssertionError("unused"))
        ),
        needs=lambda: M.layer,
        use=_lists_the_source,
    ),
}

SKIPPED: dict[str, str] = {}
