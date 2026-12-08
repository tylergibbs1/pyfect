- `filter`, `filter_map`, `map_try_catch` and `with_schema` on a flag or argument made with
  `or_else` or `or_else_result` report a rejected value as a `ValidationError`, as Effect 4.2
  does; `map_try_catch` raised `ValueError` when the param was built and the others died when
  a value was rejected. A param with one flag or argument still reports an `InvalidValue`
  ([Effect-TS/effect#11527](https://github.com/Effect-TS/effect/pull/11527)).
