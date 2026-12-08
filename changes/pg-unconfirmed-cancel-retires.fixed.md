- A pooled PostgreSQL session whose statement cancel PostgreSQL did not confirm now fails every
  later statement with a `ConnectionError` ("PgConnection: Connection retired after unconfirmed
  cancellation"), the current checkout's and those already queued included, instead of running
  them where the late cancel could hit one; the pool replaces it, as Effect 4.2.1 does
  ([#11208](https://github.com/Effect-TS/effect-smol/pull/11208)).
