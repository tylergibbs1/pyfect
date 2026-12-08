- A SQL client's configured `span_attributes` replace the driver's own attributes of the same name
  (`db.namespace`, `server.address`, ...) on statement spans and in their names, where the
  driver's used to win; `db.query.text` still shows the statement run, as in Effect 4.2
  ([Effect-TS/effect#11255](https://github.com/Effect-TS/effect/pull/11255)).
