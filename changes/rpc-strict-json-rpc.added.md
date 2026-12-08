- `rpc.serialization.json_rpc`, `nd_json_rpc` and their layers take `strict=True` for plain
  JSON-RPC 2.0 peers: requests carry only `jsonrpc`, `id`, `method` and `params`, a discarded
  call is a notification, a failure is sent as its typed error's `code` and `message` (else
  `-32603 Internal error`), and no control messages or stream chunks are written. Over a strict
  serialization, socket clients send no pings and HTTP clients finish a notification on a 2xx
  status without reading the body. `RpcSerializationService.supports_control_messages` says
  whether a format carries control messages
  ([Effect-TS/effect#11563](https://github.com/Effect-TS/effect/pull/11563)).
