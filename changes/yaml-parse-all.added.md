- `yaml.parse_all(text)` reads a YAML stream, documents separated by `---` and `...`, into a list
  with one value per document (`[]` for text holding none), each with its own anchors, returning a
  `Result` with an `EncodingError`, as Effect 4.2.1's `Yaml.parseAll`
  ([Effect-TS/effect@3fae6ad](https://github.com/Effect-TS/effect/commit/3fae6adab36436cc7f3ca8f57213b33a7c4387ff)). `yaml.parse` reads content on a
  `---` line (`--- [1, 2]`, `--- |`) as the document's, and its error for a stream points to
  `parse_all`.
