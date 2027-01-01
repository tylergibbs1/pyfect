- `cluster`: SQL message storage no longer reports a request with a primary key as saved when it
  stored something else. On SQLite, one whose message id another request already had was dropped
  without an error, and on MySQL a payload over the column's 64 KB was cut to fit. Both saves now
  fail with a `PersistenceError`, on MySQL unless strict SQL mode is turned off, and the error of a
  taken id names the broken constraint on MySQL too. A true duplicate is still reported as one
  ([Effect-TS/effect#12617](https://github.com/Effect-TS/effect/pull/12617)).
