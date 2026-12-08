- `Pool` no longer starts another acquisition after a failed checkout when no borrower is still
  waiting: a resize a borrower asked for stops once an acquisition failed and nobody sleeps
  for the next result ([Effect-TS/effect#11038](https://github.com/Effect-TS/effect/pull/11038)).
