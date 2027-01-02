- `Queue.peek` on a zero-capacity queue gives the item of the offer that waits, and leaves the offer
  waiting ([Effect-TS/effect#12338](https://github.com/Effect-TS/effect/pull/12338)). Before, it did
  not see that offer and waited for a new one, which then went ahead of it. A program that used
  `peek` to wait for the next offer should `take` the one that waits first.
