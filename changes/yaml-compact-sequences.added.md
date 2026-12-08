- `yaml.parse` and `yaml.parse_all` read compact nested block sequences (`- - value`), which they
  rejected, as Effect 4.2.1 does (YAML 1.2.2 example 8.15).
