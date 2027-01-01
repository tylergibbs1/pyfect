- `Channel` and `Stream`'s `catch_if`, `catch_tag`, `catch_filter`, `catch_reason` and
  `catch_reasons` fail with the whole cause when they don't handle the error: its interruptions,
  annotations (the span it failed in) and other errors, except later ones they would have handled.
  They kept only the first error. The same holds for `HttpClient`'s `catch_tag`
  ([Effect-TS/effect#12438](https://github.com/Effect-TS/effect/pull/12438)).
