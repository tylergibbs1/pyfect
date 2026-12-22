- `schema.getter.collect_bracket_path_entries` raises `TypeError: Circular reference at user[self]`
  for a tree that contains itself, where it ran into a `RecursionError`
  ([Effect-TS/effect#11765](https://github.com/Effect-TS/effect/pull/11765)).
