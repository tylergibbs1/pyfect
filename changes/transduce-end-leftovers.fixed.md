- `Stream.transduce` runs its sink on what the last run left over once the stream has ended or
  failed. Those items were dropped: with a sink that reads up to four items, keeps the first and
  leaves the rest over, `stream.make(1, 2, 3)` gave only `1`. A sink that uses none of what was left
  over, such as a parser at an incomplete message, still ends the stream
  ([Effect-TS/effect#12237](https://github.com/Effect-TS/effect/pull/12237)).
