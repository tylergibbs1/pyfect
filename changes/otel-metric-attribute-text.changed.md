- `otel.metrics`: an attribute value that is not a string, which only untyped code can pass, is
  exported as its text ([Effect-TS/effect#10987](https://github.com/Effect-TS/effect/pull/10987)).
  It was exported as the number or boolean it was. Compare with text in queries on such an attribute.
