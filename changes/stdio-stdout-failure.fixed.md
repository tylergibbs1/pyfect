- `ai`, `rpc`: a stdio server whose standard output fails logs why to standard error and ends with
  exit code 1, and so does `McpServer.layer_stdio` when its standard input fails. An MCP server ended
  with 130 and logged nothing, as if the client had closed the input. An RPC server logged nothing,
  lost the response and tried again every 500 ms, so it ran on for a client that could no longer hear
  it ([Effect-TS/effect#12145](https://github.com/Effect-TS/effect/pull/12145)).
