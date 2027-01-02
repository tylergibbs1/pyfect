- `json_rpc(strict=True)` and `nd_json_rpc(strict=True)` refuse a message without
  `"jsonrpc": "2.0"`, one whose `id` is not a string or an integer, and a value that is no message at
  all: `decode` raises `JsonRpcDecodeError` and a server answers `-32600 Invalid Request`. They were
  served or skipped. Use the formats without `strict` for a peer that leaves `jsonrpc` out.
