- `ai.openrouter` streams a `tool-params-end` for every tool call, also one whose arguments never
  parsed and that is sent as `{}`
  ([Effect-TS/effect#12153](https://github.com/Effect-TS/effect/pull/12153)). Such a call had none.
  Read the arguments from the `tool-call` part: the deltas gathered at a `tool-params-end` may not
  be JSON.
