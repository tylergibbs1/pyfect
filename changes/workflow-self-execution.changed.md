- Workflows: a workflow that waits for its own execution (`execute` with a payload that gives its
  own execution id) dies with a message saying it `cannot await itself`
  ([Effect-TS/effect#10868](https://github.com/Effect-TS/effect/pull/10868)). It waited for itself
  forever. Pass `discard=True` to start it without waiting, which is still allowed.
