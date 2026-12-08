- `ai.mcp_server`: a toolkit tool whose success encodes only an absent result (the default,
  `S.Void`, `S.Undefined`, a suspension or a union of them) lists no `outputSchema` on MCP
  2026-07-28, where clients rejected its calls, and answers with no content; a tool whose
  result is a present `null` (`S.Null`, `S.Union(S.String, S.Undefined)`) keeps its schema and
  answers `structuredContent: null`. `tool.make`'s default success schema is now `S.Void`, as in
  Effect, so `success=S.Null` declares a `null` result
  ([Effect-TS/effect#11161](https://github.com/Effect-TS/effect/pull/11161)).
