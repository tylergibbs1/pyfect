- `cluster`: an entity whose handlers fail again at every restart no longer holds up the other
  entities on its runner. Another persisted request to it, or an acknowledged chunk of a persisted
  stream from it, made the runner's one storage reader wait for its handlers to be ready, so no
  persisted request on that runner was delivered until they were. The reader now leaves such a
  request for the next restart, which runs it after the ones before it, and goes on
  ([Effect-TS/effect#12213](https://github.com/Effect-TS/effect/pull/12213)).
