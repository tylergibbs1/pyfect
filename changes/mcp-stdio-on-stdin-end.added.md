- `ai.mcp_server.layer_stdio(on_stdin_end="interrupt")` and `run_stdio(on_stdin_end=...)`
  stop a stdio server when standard input ends: what is queued is written, the output ends
  and the requests in flight are interrupted, answered with nothing and without
  `notifications/cancelled` for what they asked of the client. The default, `"drain"`,
  answers them first
  ([f22c052](https://github.com/Effect-TS/effect/commit/f22c0528865c89cdf8b3ed67d55910e00969bee8)).
