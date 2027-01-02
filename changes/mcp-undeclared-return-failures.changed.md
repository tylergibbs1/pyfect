- `ai.mcp_server`: an `AiError` that a tool with `failure_mode="return"` does not declare is
  answered with the generic internal error, and logged and reported
  ([Effect-TS/effect#11256](https://github.com/Effect-TS/effect/pull/11256)). It was sent to the
  client as JSON. To send it, declare it in the tool's `failure`.
