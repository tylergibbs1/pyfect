- `ai.mcp_server`: a message that is not JSON-RPC 2.0, or has neither a `method`, a `result` nor an
  `error`, is answered with error -32600 and a null id over stdio and in a batch, as Effect does. It
  was answered with the id it held. Send `"jsonrpc": "2.0"` with every message.
