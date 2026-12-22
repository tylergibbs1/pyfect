- `date_time.make_zoned_from_string` gives `None`, and `S.DateTimeZonedFromString` a parse error,
  for a string whose time in its zone falls before year 1 or after year 9999, where both raised
  `OverflowError`.
