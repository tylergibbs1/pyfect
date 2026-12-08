- An RPC server middleware that raises when applied fails only that request, with a defect,
  instead of ending every request of the client when `disable_fatal_defects` is set
  ([Effect-TS/effect#11130](https://github.com/Effect-TS/effect/pull/11130)).
