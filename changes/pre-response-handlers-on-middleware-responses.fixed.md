- `to_handled` runs pre-response handlers on a response that middleware returns without
  running the app, and a pre-response handler that fails runs once and the request gets a 500,
  as in Effect 4.2
  ([dc1ebd4](https://github.com/Effect-TS/effect/commit/dc1ebd4)).
