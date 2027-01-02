- `ai.ag_ui.from_stream_parts` gives every message a fresh id from `IdGenerator`, opens one for a
  delta that came without a start part, and closes what is open at the end of a round
  ([Effect-TS/effect#12304](https://github.com/Effect-TS/effect/pull/12304)). It used the provider's
  part ids, which can repeat, so a client could merge two messages. To choose the ids, provide an
  `IdGenerator`.
