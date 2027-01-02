- `ai.mcp_server`: the span of a `tools/call` answered with `isError` has `error.type` set to the
  tag of the tool's declared failure, or `_OTHER`
  ([Effect-TS/effect#11985](https://github.com/Effect-TS/effect/pull/11985)). It was `tool_error`
  for every one. An alert or a dashboard that looks for that value should look for a span that ended
  as failed.
