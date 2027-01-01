- `encoding.sse`: `decode`, `decode_schema` and `decode_data_schema` no longer drop the events that
  follow a `retry:` line. They read on and fail with `Retry` when the text ends, with the latest
  delay and, in `last_event_id`, the ID of the last finished event block. An error of the text's own
  stream is reported as itself. `Parser` has a `last_event_id` property
  ([Effect-TS/effect#12743](https://github.com/Effect-TS/effect/pull/12743)).
