- `mcp_server.layer_http` says why it refuses a request, in a JSON-RPC error body: a disallowed
  `Origin` (403), `Content-Type` (415), `Accept` (406), an unknown or ended session (404) and a
  refused batch (400) had an empty one, and so did a refused `DELETE`. An unsupported version's
  message lists the supported ones, on every transport. One status changes: a batch whose only
  problem is its unknown or ended session is answered 404 instead of 400, as a single message
  is and as MCP 2025-03-26 requires, so the client knows to start a new session (from Effect
  #10941).
