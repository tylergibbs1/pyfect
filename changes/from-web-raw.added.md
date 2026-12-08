- `web_handler.response_from_web(response, raw=True)` hands a streamed Web body on as it is,
  and `response_to_web` sends a raw async iterable body unchanged instead of wrapping it; its
  reader owns closing it ([Effect-TS/effect#11536](https://github.com/Effect-TS/effect/pull/11536)).
