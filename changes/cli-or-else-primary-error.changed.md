- `cli`: `or_else` and `or_else_result` report an invalid primary flag or argument, unless the
  alternative was given too
  ([Effect-TS/effect#11527](https://github.com/Effect-TS/effect/pull/11527)). The invalid value was
  dropped for the alternative's default or the one after it, so `--port abc` ran the command on the
  default port. Accept such a value in the alternative's own parser if it should still work.
