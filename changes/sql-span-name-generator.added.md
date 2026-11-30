- `sql.statement.SpanNameGenerator`, a reference that names statement spans: provide a function
  from the client's span attributes to a name (`SpanNames`). It is read each time a statement
  runs, streams included, and by a D1 `batch` of one statement. Default names, span attributes
  and the spans of transactions and larger batches don't change
  ([Effect-TS/effect#10961](https://github.com/Effect-TS/effect/pull/10961)).
