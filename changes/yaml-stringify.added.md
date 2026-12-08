- `yaml.stringify(value, indent=2)` and `yaml.stringify_all(values, indent=2)` print values as
  block-style YAML, returning a `Result` with an `EncodingError` that names the path of a value
  they cannot print, as Effect 4.2.1's `Yaml.stringify` and `Yaml.stringifyAll`. Strings are
  quoted when `parse` (or a YAML 1.1 reader) would read them as another type, multiline strings
  print as literal block scalars, and a class's `to_json` is applied as `JSON.stringify` applies
  it. Unlike Effect, a whole `float` prints as `1.0`, so `parse` reads it back as a `float`
  ([Effect-TS/effect@24e1b04](https://github.com/Effect-TS/effect/commit/24e1b04d00660d7b515cb36f6e1437517599cdc8)).
