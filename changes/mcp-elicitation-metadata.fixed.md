- `ai.mcp_schema`: a titled elicitation enum option keeps its other keys (a `description`, an
  extension such as `x-openai-thumbnail`) through decoding and encoding. On MCP 2026-07-28 an
  `InputRequired` elicitation form keeps extension keys on the form, its fields, their items
  and options, and a field whose `enum` or `oneOf` is malformed is an internal error instead of
  reaching the client as a plain string field
  ([Effect-TS/effect#11560](https://github.com/Effect-TS/effect/pull/11560)).
