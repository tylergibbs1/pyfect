- `ai.mcp_server`: the span of a `tools/call` whose result has `isError` ends as failed. It ended as
  successful, so failed tool calls were missing from the error rate of a trace backend. Its error
  names the tag of the tool's declared failure; `error.type` stays `tool_error`, and the client
  gets the same result as before
  ([Effect-TS/effect#11985](https://github.com/Effect-TS/effect/pull/11985)).
