- An RPC stdio server over `nd_json_rpc` skips lines of only spaces or tabs, and answers a JSON
  value that is not a JSON-RPC message (`42`, `{"id": 5}`, `[]`) with `-32600 Invalid Request`
  instead of dropping or misreading it. A parser made with `on_decode_error` reports such a
  value as `rpc.serialization.JsonRpcDecodeError`
  ([Effect-TS/effect#11118](https://github.com/Effect-TS/effect/pull/11118)).
