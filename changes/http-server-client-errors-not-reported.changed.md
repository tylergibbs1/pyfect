- `http`: a server no longer sends the `SchemaError`s it answers with a 400, nor the
  `NoSuchElementException`s it answers with a 404, to error reporters
  ([Effect-TS/effect#10976](https://github.com/Effect-TS/effect/pull/10976)). An error that gives its own response with
  `__http_response__` is still reported. To hear of the others, report them in the handler, for
  example `handler.tap_cause(error_reporter.report)`.
