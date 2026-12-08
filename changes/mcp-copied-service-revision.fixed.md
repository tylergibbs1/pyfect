- `ai.mcp_server`: a copy of the `McpServerService` (`copy.copy`, to replace a method such as
  `add_tool_source`) counts list changes with the server it copies, so a client that
  initializes through either drops the same stale `list_changed` notifications; the copy counted
  on its own ([Effect-TS/effect#11274](https://github.com/Effect-TS/effect/pull/11274)).
