- `ai.mcp_server` and `ai.mcp_test`: `registrations` may hold handlers that use `McpRequestContext`,
  which the server provides to each request. Their types kept it as a requirement of the server,
  which nothing could provide.
