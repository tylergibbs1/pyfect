- `ai.mcp_server.run_stdio` and `layer_stdio` answer a line that is not valid UTF-8 with a parse
  error (-32700). Its bad bytes became `U+FFFD`, so a tool could run with arguments its caller never
  wrote. A client that writes another encoding has to write UTF-8.
