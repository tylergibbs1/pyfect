- `fx.fn("name", capture_stack_trace=False)` and `fx.fn(capture_stack_trace=False)` skip reading
  each call's call site: the call runs in the definition's stack frame alone, and a named
  function keeps its span ([Effect-TS/effect#11082](https://github.com/Effect-TS/effect/pull/11082)).
