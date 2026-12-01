- `mcp_server.register_toolkit`: a handler's `InvalidParams` that its tool doesn't declare
  reaches the client with its message, as from `add_tool`. It was logged and answered as an
  internal server error. A declared one is answered as before (from Effect #10942).
