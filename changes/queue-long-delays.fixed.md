- `PersistedQueue`: an offer with a very long `delay` is stored, or fails with `PersistedQueueError`
  when the database can't hold the time the delay ends. MySQL reported such an offer as stored and
  dropped it, SQL Server refused delays over 68 years, and SQLite stored a row it never delivered. A
  repeated offer of a known `id` is still ignored whatever its delay
  ([Effect-TS/effect#12413](https://github.com/Effect-TS/effect/pull/12413)).
