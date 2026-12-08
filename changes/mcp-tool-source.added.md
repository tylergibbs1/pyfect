- `ai.mcp_server.tool_source` and `register_tool_source`: tools a server lists and calls per
  request, for names no tool is registered under. `list` runs on every `tools/list`, `call`
  serves the names `owns` accepts and fails with `NoSuchElementException` for a tool it does not
  know; MCP middleware runs around both, and visibility checks filter each listed tool
  ([Effect-TS/effect#10981](https://github.com/Effect-TS/effect/pull/10981)).
