- A stream atom whose new run ends without an item now fails with `NoSuchElementException`, which
  keeps the previous value as its `previous_success`; it showed that value as the new run's
  result. To go on showing it, read it with `async_result.value`
  ([Effect-TS/effect#10835](https://github.com/Effect-TS/effect/pull/10835)).
