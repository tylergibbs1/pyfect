- `cron.next`, `cron.prev`, `cron.sequence` and `schedule.cron` follow the system zone's DST
  changes when neither the cron nor the input names a zone. They kept the offset of the
  current time, so a match after a change came an hour off (Effect #10936).
