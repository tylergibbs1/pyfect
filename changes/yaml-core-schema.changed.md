- `yaml.parse` reads unquoted numbers, booleans and nulls by the YAML 1.2 core schema, as Effect 4.2
  and other YAML 1.2 readers do. Some values change without an error. Digits with leading zeros are a
  number: `012` was text and is 12, so quote postal codes, phone numbers and other identifiers
  (`"01234"`). `1_000`, `0X1F` and `-0x10` were numbers and are text: write `1000`, `0x1F` and `-16`.
  `tRuE`, `nULL` and `.iNf` were a boolean, `None` and an infinity and are text: write `true`, `null`
  and `.inf` (or `True` and `TRUE`).
