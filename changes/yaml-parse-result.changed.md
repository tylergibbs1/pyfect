- `yaml.parse` returns a `Result`, as `yaml.parse_all`, `toml.parse` and Effect's `Yaml.parse` do:
  `Ok` with the value, or `Err` with an `EncodingError`. It raised `ValueError`, which pyright could
  not see, so a caller who forgot it crashed on a bad file. Match on the `Result`, or write
  `yaml.parse(text).get_or_raise()` to get the value and raise the `EncodingError`, which is not a
  `ValueError`.
