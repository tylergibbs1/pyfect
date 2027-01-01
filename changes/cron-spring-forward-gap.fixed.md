- `cron.next`, `cron.prev` and `cron.sequence`, and with them `schedule.cron` and `cluster_cron`, no
  longer leave out times around a daylight saving change that skips an hour. A time the clocks skip
  runs later by what they skipped (02:30 at 03:30), and the search missed it when it began after the
  change, or when another time matched in between: `0 0,50 3 * * *` in Pacific/Chatham lost one of
  its two runs that day
  ([Effect-TS/effect#12421](https://github.com/Effect-TS/effect/pull/12421)).
