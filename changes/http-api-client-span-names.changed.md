- `http_api.client`: the client span of an endpoint is named by its method and declared path
  (`GET /users/:id`, was `GET`) and records the path as `url.template`
  ([Effect-TS/effect#11273](https://github.com/Effect-TS/effect/pull/11273)). `http.client.SpanNameGenerator` takes
  the template as a second argument, `None` for other requests. Provide
  `lambda request, _template: request.method` for the old names.
