- `ai.mcp_server.run_stdio` takes `registrations=`, layers it builds before it reads the first
  request. It and `layer_stdio` take `max_buffer_size=`, the most bytes in an input line: 16 MiB by
  default, or `"unbounded"`
  ([Effect-TS/effect#12145](https://github.com/Effect-TS/effect/pull/12145)).
