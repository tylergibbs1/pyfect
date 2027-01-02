- `rpc`: an ndjson line that is not valid UTF-8 is refused with `NdjsonDecodeError`
  ([Effect-TS/effect#12097](https://github.com/Effect-TS/effect/pull/12097)). Its bad bytes became
  `U+FFFD`, so a call could run with a payload its caller never wrote. A peer that writes another
  encoding has to write UTF-8. `max_buffer_size` counts the bytes of a line received as bytes,
  where it counted characters: raise it if you set it close to your longest non-ASCII line.
