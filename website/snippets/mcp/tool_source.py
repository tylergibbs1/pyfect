from typing import Any, TypedDict

import pyfect as fx
from pyfect import layer
from pyfect import schema as S
from pyfect.ai import mcp_protocol, mcp_schema, mcp_server, mcp_test, tool, toolkit

# Tools another system owns: listed and called on each request, not registered.
remote_tools = {"echo": "Repeat the text", "shout": "Repeat the text in capitals"}


def list_tools() -> list[mcp_schema.Tool]:
    return [
        {"name": name, "description": text, "inputSchema": {"type": "object"}}
        for name, text in remote_tools.items()
    ]


def call(name: str, arguments: dict[str, Any]):
    if name not in remote_tools:
        return fx.fail(fx.NoSuchElementException())
    text = str(arguments.get("text", ""))
    result: mcp_schema.CallToolResult = {
        "content": [{"type": "text", "text": text.upper() if name == "shout" else text}]
    }
    return fx.succeed(result)


Remote = mcp_server.tool_source(list=fx.sync(list_tools), call=call)


class Division(TypedDict):
    a: float
    b: float


class DivideByZero(S.TaggedError):
    a: float


Divide = tool.make("divide", parameters=S.Struct(Division), success=S.Number, failure=DivideByZero)
Math = toolkit.make(Divide)


def divide(params: Division, _: Any):
    if params["b"] == 0:
        return fx.fail(DivideByZero(a=params["a"]))
    return fx.succeed(params["a"] / params["b"])


Local = mcp_server.toolkit(Math).pipe(layer.provide(Math.to_layer(Divide.handler(divide))))


@fx.fn
def program():
    client = yield from mcp_test.make_client(
        layer.merge(Local, Remote), protocols=(mcp_protocol.v2025_11_25,)
    )
    tools = yield from client.list_tools()
    print([t["name"] for t in tools["tools"]])
    shouted = yield from client.call_tool({"name": "shout", "arguments": {"text": "hi"}})
    print(shouted["content"])
    # The server classifies the tool errors it makes in _meta.
    failed = yield from client.call_tool({"name": "divide", "arguments": {"a": 1, "b": 0}})
    info = failed.get("_meta", {})[mcp_schema.TOOL_ERROR_META_KEY]
    print(failed.get("isError"), S.decode_unknown_sync(mcp_schema.TOOL_ERROR_INFO)(info))


fx.run_main(program().pipe(fx.scoped))
