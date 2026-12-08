- `ai.tool.HandlerContext.model_output` sets the parts the model sees of a tool call's final
  successful result, in place of the tool's `to_model_output` and its encoded result; the last
  call wins, and preliminary results and failures ignore it. A `HandlerContext` built by hand
  needs no `model_output`: its default does nothing
  ([Effect-TS/effect@ad548eb](https://github.com/Effect-TS/effect/commit/ad548ebad0d6bf4807438d629a3405d08a060758)).
