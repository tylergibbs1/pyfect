- `date_time.make_zoned_from_string` and `S.DateTimeZonedFromString` read back exactly what
  `format_iso_zoned` writes when a named zone's old offset has seconds:
  `1900-01-01T05:21:10.000+05:21[Asia/Kolkata]` came back 10 seconds off, others up to 30, or on
  the other side of a zone change
  ([Effect-TS/effect#12006](https://github.com/Effect-TS/effect/pull/12006)).
