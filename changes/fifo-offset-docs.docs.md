- **`FileSystem.stream` on a FIFO and waiting for a line.** The `FileSystem.stream` docstring says
  that a FIFO has no positions, so `offset` doesn't skip any of its bytes. The line timeout example
  in the streams guide now shows a timeout, a line and the end of the input, which `take()` reports
  as `Done`.
