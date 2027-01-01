- `ai`, `rpc`: a stdio server answers a line over its size limit once and serves the lines after it.
  An MCP server ended at a line over 16 MiB; it now answers with a parse error (`-32700`) as soon as
  the limit is passed and skips the rest. An RPC server given a line over `max_buffer_size` that
  names no request lost the requests that arrived just before it in the same read, and took the rest
  of the line for more lines. With `strict=True`, its answer is `-32700 Parse error` rather than
  `-32603 Internal error`
  ([Effect-TS/effect#12097](https://github.com/Effect-TS/effect/pull/12097)).
