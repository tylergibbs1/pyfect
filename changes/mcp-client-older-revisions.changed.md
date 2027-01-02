- `ai.mcp_client` also speaks 2025-03-26 and 2025-06-18 (`protocol=mcp_protocol.v2025_06_18`)
  ([Effect-TS/effect#10943](https://github.com/Effect-TS/effect/pull/10943)). It spoke 2025-11-25
  and 2026-07-28 only. `McpClientService.protocol_version` can be any of the four, so an exhaustive
  match on it needs two more cases.
