- `encoding.yaml.parse` and `parse_all` read only spaces and tabs as white space (YAML 1.2.2
  §5.5): NBSP, U+2028, U+2029 and the other characters JavaScript's `trim` strips are content,
  where they were trimmed from values, keys and continuation lines. Plain flow keys convert as
  block keys do (`{0x10: 1}` is `{"16": 1}`, `{null: 1}` is `{"": 1}`), as in Effect 4.2.1.
