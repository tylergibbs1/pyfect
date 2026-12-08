- `rpc.server.ServerOptions(on_invalid_request=...)` sees each request rejected before dispatch
  (an unknown tag, or an invalid payload, headers or id) as an `rpc.server.InvalidRequest`,
  before the rejection is sent; the rejection is unchanged whatever the hook does
  ([Effect-TS/effect#11282](https://github.com/Effect-TS/effect/pull/11282)).
