- `Effect.catch_filter` without `or_else` fails with the value the filter rejects (`Err(rest)`
  fails with `rest`), as `Stream`'s and `Channel`'s do, and its error type is that value's
  ([Effect-TS/effect#12220](https://github.com/Effect-TS/effect/pull/12220)). It used to fail with
  the original cause and keep the original error type. A cause's later typed errors go through the
  filter too; those it accepts are left out. A filter that returns `Err(error)` with the error it
  was given is unaffected. To keep the original error, return it: `Err(error)`.
