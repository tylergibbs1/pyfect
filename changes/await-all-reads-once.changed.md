- `Fiber.await_all` and `Fiber.join_all` read their iterable once, when the effect runs, and a
  supervisor's `on_block` gets a list of the fibers, as Effect 4.2's do; it got `None`.
  `await_all` read the next fiber only once the one before was done, so a list that grew while it
  waited was waited for to its end. To wait for fibers added later, call it again for those.
