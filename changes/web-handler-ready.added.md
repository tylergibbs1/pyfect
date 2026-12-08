- `to_web_handler_layer`, `to_web_handler_layer_with` and `router.to_web_handler` return a
  `ready()` to await: it returns once the layer is built and the handler installed, and raises
  the build's error if it failed, so a host can wait before accepting requests
  ([Effect-TS/effect#11177](https://github.com/Effect-TS/effect/pull/11177)).
