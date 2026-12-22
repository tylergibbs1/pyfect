- Concurrent `for_each` and `all` when a child ends while its siblings are still being started (a
  later item's first step, or the function mapping it, settles what the child waits for). A
  failure then starts no further item, is reported with the failure of the item being started,
  and ends the call only once the interrupted children have finished cleaning up; before, a later
  item still ran, the second failure was lost and the call returned with a finalizer still
  running. A child that ends this way without failing no longer makes the item being started run
  twice and leave `None` in another one's place in the results. Schema parses with `concurrency`
  report the second failure too
  ([Effect-TS/effect#12054](https://github.com/Effect-TS/effect/pull/12054)).
