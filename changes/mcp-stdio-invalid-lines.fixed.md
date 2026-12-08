- `ai.mcp_server`'s stdio transport answers a line holding JSON that is not a JSON-RPC message
  (no `method`, `result` or `error`) with `-32600 Invalid Request` and a `null` id, as Effect
  does, instead of echoing the id it found
  ([4641c9c](https://github.com/Effect-TS/effect/commit/4641c9c7f75cd101f291dffca586c552c4a8aeeb)).
