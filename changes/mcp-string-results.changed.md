- `ai.mcp_server`: a toolkit tool whose success JSON Schema is a string (`success=S.String`) answers
  with the string as plain text and lists no `outputSchema`, on every revision
  ([Effect-TS/effect#11179](https://github.com/Effect-TS/effect/pull/11179)). On 2026-07-28 it sent
  the string's JSON text, in quotes, and the string as `structuredContent`. For a typed result, wrap
  the string in a `Struct`.
