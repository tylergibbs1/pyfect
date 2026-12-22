- `rpc`: a message over the size limit (16 MiB by default) fails only the call it belongs to. One
  such request, reply or stream chunk made a `layer_schema_binary()` connection unusable: every
  other call on it failed, and so did every later one until the client's ping timed out, or for
  good when it was the server that refused the frame. With `layer_ndjson` it failed every call of
  the connection, over HTTP every call of the batch. Now the call fails with
  `MaxBufferSizeExceeded` as its defect (a request) or as the cause of its `RpcClientError` (a
  reply or a chunk, whose stream the server stops), and the others go on, also when the peer runs
  an earlier release. A connection of which nothing more can be read is closed and made again
  ([Effect-TS/effect#11685](https://github.com/Effect-TS/effect/pull/11685)).
