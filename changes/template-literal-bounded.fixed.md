- `S.TemplateLiteral` and `S.TemplateLiteralParser` match in bounded time: a template of plain
  strings, numbers and literals whose backtracking split runs out of its budget is split by one
  linear scan, with the same segments, where some inputs took time quadratic in their length. A
  `schema.ast.TemplateLiteral` keeps a snapshot of the parts it was given, so changing that list
  afterwards changes neither parsing nor its representation, as in Effect 4.2.1
  ([Effect-TS/effect#11586](https://github.com/Effect-TS/effect/pull/11586)).
