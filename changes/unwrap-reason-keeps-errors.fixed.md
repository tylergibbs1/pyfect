- `unwrap_reason`, on effects, streams and channels, maps every `tag` error in the cause to its
  reason and keeps the rest of the cause; it failed with the first reason alone. An effect's or
  layer's `catch_tag`, `catch_if` and `catch_reason` that don't handle the first error no longer
  fail with a later error they say they remove
  ([Effect-TS/effect#12220](https://github.com/Effect-TS/effect/pull/12220)).
