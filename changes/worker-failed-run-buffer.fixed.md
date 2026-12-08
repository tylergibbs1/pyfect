- `Worker.run` drops the messages `send` kept for a worker that never got ready, so a later
  run's worker no longer receives messages meant for a failed one
  ([Effect-TS/effect#11362](https://github.com/Effect-TS/effect/pull/11362)).
