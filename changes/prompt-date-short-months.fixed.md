- `prompt.date` no longer changes to the wrong month or loses the day when the month or year is
  edited: one month up from January 31 gives February 29, and was March 2. The day is limited
  to the new month's last, and comes back as the edit goes on to a longer month
  ([Effect-TS/effect#12448](https://github.com/Effect-TS/effect/pull/12448)).
