- `ai.openai`: a response that calls `ApplyPatch`, `Shell` or `LocalShell`, which your program
  runs, finishes with `"tool-calls"`. It finished with `"stop"`, so `Chat.stream_text` with
  `max_steps` ran the call and never sent its result to the model
  ([Effect-TS/effect#11887](https://github.com/Effect-TS/effect/pull/11887)).
