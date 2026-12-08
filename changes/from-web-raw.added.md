- `web_handler.response_from_web(response, raw=True)` hands a streamed Web body on as it is:
  `response_to_web` sends that body itself, not under the abort signal, and its reader owns
  closing it. Other raw bodies still stop when the client aborts
  ([Effect-TS/effect#11536](https://github.com/Effect-TS/effect/pull/11536)).
