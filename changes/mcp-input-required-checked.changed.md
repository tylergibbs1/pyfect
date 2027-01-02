- `ai.mcp_schema.InputRequired(...)` raises a `SchemaError` when it is given neither
  `input_requests` nor `request_state`, a request of an unknown method, or `params` that are not an
  object. Such a value was made, and the request it answered got an internal error. Pass one of
  `McpInputRequest`'s three forms.
