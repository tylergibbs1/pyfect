- `web_handler.response_from_web` reads the Web response's body when the response is sent, so
  a `WebResponse.buffer()` called after it no longer fails with "body already read"
  ([Effect-TS/effect@097a8ce](https://github.com/Effect-TS/effect/commit/097a8ce)).
