- A batched RPC request (`layer_protocol_http(batch=...)`) runs in a root `RpcClient.batch` span with a
  link to the span of every call in it
  ([Effect-TS/effect#10820](https://github.com/Effect-TS/effect/pull/10820)). Its HTTP span was a child
  of the call that opened the batch: look for it under `RpcClient.batch`, and follow the links to the
  calls.
