- `ai.openai_compat`: an error the server sends inside a stream is reported. `stream_text` dropped an
  `{"error": ...}` event, ended with `stop` or `tool-calls`, and ran the handlers of the tool calls
  received so far. The stream now has an `error` part with what the server sent and finishes with the
  reason `error`, and no handler runs, as with the other providers
  ([Effect-TS/effect#12242](https://github.com/Effect-TS/effect/pull/12242)).
