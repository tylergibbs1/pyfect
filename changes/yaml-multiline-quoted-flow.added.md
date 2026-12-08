- `yaml.parse` and `yaml.parse_all` read quoted scalars that span lines inside flow collections
  (`["a\n  b"]` is `["a b"]`), folded as in block context, which they rejected, as Effect 4.2.1
  does.
