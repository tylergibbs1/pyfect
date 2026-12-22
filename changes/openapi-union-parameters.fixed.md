- `http_api.openapi`: the document of an endpoint whose `query`, `params`, `headers` or `GET`
  payload is a union of structs lists its parameters. It listed none. Each property that some
  member accepts is one, required when every member requires it, with the schemas of the members
  joined ([Effect-TS/effect#11982](https://github.com/Effect-TS/effect/pull/11982)).
