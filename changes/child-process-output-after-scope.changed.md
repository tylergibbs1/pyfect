- `process`: reading a command's output after its scope has closed always fails with a
  `PlatformError` ([Effect-TS/effect#12224](https://github.com/Effect-TS/effect/pull/12224)). It
  gave what had arrived and then ended, so output cut short looked whole. Read the output inside the
  scope, or `handle.unref` the process first.
