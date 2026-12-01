- `mcp_server`: a tool, resource, resource template or prompt is listed as it was registered.
  Changing a tool's `Meta`, a raw JSON Schema's nested values or a descriptor passed to
  `McpServer.add_tool` (and the other `add_` methods) afterwards changed what clients saw
  (from Effect #10982).
