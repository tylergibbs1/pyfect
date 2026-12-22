"""The span of a ``tools/call`` whose result has ``isError`` ends as failed, and the client still
gets the result (Effect-TS/effect#11985).

Effect also changed ``error.type`` from ``tool_error`` to the failure's tag or ``_OTHER``. That
value is documented and a dashboard can match on it, so pyfect keeps it and names the tag in the
span's error.
"""

from __future__ import annotations

from typing import Any, TypedDict

import pytest
from oracle._mcp_http import HttpHarness, http_harness, initialize_session, read_message
from oracle._mcp_http import server_layer as mcp_server_layer

import pyfect as fx
from pyfect import layer, testing
from pyfect import schema as S
from pyfect.ai import mcp_protocol as P
from pyfect.ai import mcp_schema, tool, toolkit
from pyfect.ai import mcp_server as M
from pyfect.exit import Failure, Success
from pyfect.queue import Queue
from pyfect.tracer import CurrentTracer, Ended, NativeSpan, Tracer


class _Location(TypedDict):
    location: str


class NotFound(S.TaggedError):
    pass


GetWeather = tool.make(
    "get_weather",
    parameters=S.Struct(_Location),
    success=S.String,
    failure=S.Union(S.String, NotFound),
    failure_mode="return",
)
Weather = toolkit.make(GetWeather)


def _weather(params: _Location, _: object) -> fx.Effect[str, str | NotFound]:
    match params["location"]:
        case "Atlantis":
            return fx.fail("unknown location")
        case "Nowhere":
            return fx.fail(NotFound())
        case "Etna":
            return fx.die("the handler broke")
        case location:
            return fx.succeed(f"sunny in {location}")


def _call(location: str) -> fx.Effect[tuple[dict[str, Any], NativeSpan], Any, Any]:
    """A ``get_weather`` call over HTTP: its response and its ended span."""

    @fx.gen
    def run():
        ended = yield from Queue[NativeSpan].unbounded()

        class _Span(NativeSpan):
            __slots__ = ()

            def end(self, end_time: int, exit: Any, /) -> None:
                super().end(end_time, exit)
                if self.attributes.get("mcp.method.name") == "tools/call":
                    ended.offer_unsafe(self)

        tools = M.toolkit(Weather).pipe(
            layer.provide_merge(Weather.to_layer(GetWeather.handler(_weather)))
        )
        app = tools.pipe(layer.provide_merge(mcp_server_layer("ToolErrors", (P.v2025_06_18,))))
        harness: HttpHarness = yield from http_harness(app)
        headers = yield from initialize_session(harness, P.v2025_06_18)
        params = {"name": "get_weather", "arguments": {"location": location}}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        response = yield from (
            harness.post(body, headers)
            .flat_map(read_message)
            .pipe(fx.provide_service(CurrentTracer, Tracer.make(_Span)))
        )
        return response, (yield from ended.take())

    return run


@testing.effect
def test_a_declared_failure_fails_the_span_and_keeps_the_tool_result():
    """fails the request span with the declared failure tag and keeps the tool result"""
    response, span = yield from _call("Nowhere")
    assert response == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": True,
            "content": [{"type": "text", "text": '{"_tag":"NotFound"}'}],
            "_meta": {mcp_schema.TOOL_ERROR_META_KEY: {"kind": "failure", "tag": "NotFound"}},
        },
    }
    assert isinstance(span.status, Ended)
    assert isinstance(span.status.exit, Failure)
    assert str(span.status.exit.cause.squash()) == "Tool call returned an error result: NotFound"
    assert span.attributes["error.type"] == "tool_error"


@pytest.mark.parametrize("location", ["Atlantis", "Etna"], ids=["untagged", "defect"])
def test_an_error_result_without_a_tag_fails_the_span(location: str) -> None:
    """fails the request span with _OTHER for an untagged tool error"""
    response, span = fx.run_blocking(fx.scoped(_call(location)))
    assert response["result"]["isError"] is True
    assert isinstance(span.status, Ended)
    assert isinstance(span.status.exit, Failure)
    assert str(span.status.exit.cause.squash()) == "Tool call returned an error result"
    assert span.attributes["error.type"] == "tool_error"


@testing.effect
def test_a_successful_result_leaves_the_span_successful():
    _, span = yield from _call("London")
    assert isinstance(span.status, Ended)
    assert isinstance(span.status.exit, Success)
    assert "error.type" not in span.attributes
