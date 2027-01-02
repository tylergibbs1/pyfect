- `http_api.endpoint`: an explicit `params` struct must declare every path parameter that starts a
  segment, also those a `prefix` adds; `ValueError` names the missing ones
  ([Effect-TS/effect#11114](https://github.com/Effect-TS/effect/pull/11114)). Such a parameter was matched as
  literal text, so the endpoint never answered. Declare it, or leave `params` out to accept any.
