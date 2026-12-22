"""An OpenAI response with a tool call the application must run finishes with ``tool-calls``
(Effect-TS/effect#11887, whose new ``ai/openai/test/OpenAiLanguageModel.test.ts`` cases the first
test ports)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownLambdaType=false
# pyright: reportPrivateUsage=false
from typing import Any

import pytest
from oracle import test_ai_openai_language_model as openai
from oracle._ai_http import MockHttp, mock_json, sse_response

import pyfect as fx
from pyfect import testing
from pyfect.ai import chat as Chat
from pyfect.ai import language_model as lm
from pyfect.ai import response as R
from pyfect.ai import toolkit as K
from pyfect.ai.openai import tool as OT

_CALL = {"id": "item_1", "call_id": "call_1", "status": "completed"}
_APPLY_PATCH: dict[str, Any] = {
    **_CALL,
    "type": "apply_patch_call",
    "operation": {"type": "delete_file", "path": "old.txt"},
}
_SHELL: dict[str, Any] = {
    **_CALL,
    "type": "shell_call",
    "environment": None,
    "action": {"commands": ["ls"], "timeout_ms": None, "max_output_length": None},
}
_LOCAL_SHELL: dict[str, Any] = {
    **_CALL,
    "type": "local_shell_call",
    "action": {"type": "exec", "command": ["ls"], "env": {}},
}


def _events(item: dict[str, Any]) -> list[dict[str, Any]]:
    at = {"output_index": 0, "item": item}
    return [
        {"type": "response.output_item.added", "sequence_number": 0, **at},
        {"type": "response.output_item.done", "sequence_number": 1, **at},
        {
            "type": "response.completed",
            "sequence_number": 2,
            "response": openai.response_body(output=[item]),
        },
    ]


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        pytest.param(_APPLY_PATCH, "tool-calls", id="apply_patch_call"),
        pytest.param(_SHELL, "tool-calls", id="shell_call"),
        pytest.param(_LOCAL_SHELL, "tool-calls", id="local_shell_call"),
        pytest.param(openai.web_search_call(), "stop", id="web_search_call"),
    ],
)
@testing.effect
def test_the_finish_reason_of_a_completed_tool_call(item: dict[str, Any], reason: str):
    """OpenAiLanguageModel / finish reasons for completed tool calls / reports $reason for $item.type"""  # noqa: E501
    options: dict[str, Any] = {
        "prompt": "Use the tool",
        "toolkit": K.make(OT.ApplyPatch(), OT.Shell(), OT.LocalShell(), OT.WebSearch()),
        "disable_tool_call_resolution": True,
    }
    generated = yield from openai._provided(
        lm.generate_text(**options), mock_json(openai.response_body(output=[item]))
    )
    streamed = yield from openai._stream_parts(_events(item), **options)
    finish = openai._first(streamed, R.FinishPart)
    assert (generated.finish_reason, finish.reason) == (reason, reason)


@testing.effect
def test_a_chat_asks_again_with_the_output_of_a_shell_call():
    tool = OT.Shell()
    toolkit = K.make(tool)
    ran = toolkit.to_layer(tool.handler(lambda _params, _: fx.succeed({"output": []})))
    rounds = iter([_events(_SHELL), _events(openai.text_output("No files"))])
    http = MockHttp(lambda request: fx.succeed(sse_response(request, next(rounds))))
    chat = yield from Chat.empty
    yield from openai._provided(
        chat.stream_text("List the files", toolkit=toolkit, max_steps=2).run_drain(),
        http,
        "gpt-4o-mini",
        None,
        ran,
    )
    assert [body["input"][-1].get("type") for body in http.bodies] == [None, "shell_call_output"]
