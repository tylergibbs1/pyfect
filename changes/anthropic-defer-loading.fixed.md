- `ai.anthropic`: a tool annotated with `tool.DeferLoading` is sent with `defer_loading` only when the
  request has a tool search tool. Claude could not find such a tool without one, and Anthropic
  rejects a request whose tools are all deferred
  ([Effect-TS/effect#12148](https://github.com/Effect-TS/effect/pull/12148)).
