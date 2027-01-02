- `ai.mcp_test`: `call_tool` and `get_prompt` fail with the `InputRequired` of a handler that asks
  for input, and take `inputResponses` and `requestState` to resume it
  ([Effect-TS/effect#11561](https://github.com/Effect-TS/effect/pull/11561)). They returned the raw
  `input_required` result. Catch the failure, and read its `input_requests` and `request_state`.
