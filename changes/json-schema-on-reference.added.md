- `json_schema.from_schema_open_api_3_1` and `from_schema_open_api_3_0` take an unstable
  `on_reference` callback, called with each `$ref` (and, for 3.1, `$dynamicRef`) the conversion
  visits in a schema position, as written, and its keyword, to collect referenced schemas
  without a second walk, as Effect 4.2's `onReference`
  ([Effect-TS/effect#10940](https://github.com/Effect-TS/effect/pull/10940)).
