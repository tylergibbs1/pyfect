- `sql.resolver.grouped` and `void`: a request whose payload does not encode keeps its `SchemaError`
  and no longer touches the rest of its batch. `grouped` asked `request_group_key` about the
  invalid payload, and a key function that raised on it failed every valid request too; a
  `with_cache` resolver cached "no such element" (or, for `void`, success) for the invalid one
  ([Effect-TS/effect#11595](https://github.com/Effect-TS/effect/pull/11595)).
