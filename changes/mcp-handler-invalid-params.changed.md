- `ai.mcp_server`: an `InvalidParams` a toolkit handler fails with is invalid input also when the
  tool declares it as its `failure`: error -32602 before 2025-11-25, and an `isError` result of kind
  `invalidInput` from then on
  ([Effect-TS/effect#10942](https://github.com/Effect-TS/effect/pull/10942)). It was an `isError`
  result with the encoded failure. To send a declared failure's fields, fail with an error class of
  your own.
