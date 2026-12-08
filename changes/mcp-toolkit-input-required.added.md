- `ai.mcp_schema.INPUT_REQUIRED` is `InputRequired`'s schema (encoded with
  `_tag: "InputRequired"` and at least one of `inputRequests` and `requestState`), and
  `MCP_INPUT_REQUEST` an `McpInputRequest`'s. A toolkit tool that declares
  `failure=INPUT_REQUIRED` (or a union holding it) and fails with an `InputRequired` asks a
  2026-07-28 client for input, as an `add_tool` handler that returns one does; older revisions
  reject it as they do for `add_tool`
  ([847e605](https://github.com/Effect-TS/effect/commit/847e6055d3397f81cbc8b2ef8911f14b308cc176), [d211297](https://github.com/Effect-TS/effect/commit/d2112974d6ece2e378f40602d594f2b43453c03e)).
