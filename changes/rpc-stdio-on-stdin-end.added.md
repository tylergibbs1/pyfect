- `rpc.server.layer_protocol_stdio_with(on_stdin_end="interrupt")` and
  `make_protocol_stdio(on_stdin_end=...)` stop a stdio server when standard input ends,
  interrupting the requests in flight instead of answering them first
  ([Effect-TS/effect@f22c052](https://github.com/Effect-TS/effect/commit/f22c052)).
