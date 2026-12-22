- An atom whose `with_equality` function raises while it is rebuilt is rebuilt again on the next
  read, which raises again or gives the new value: every read after the first returned the old
  value as if nothing had changed. A write whose comparison raises changes nothing
  ([Effect-TS/effect#12058](https://github.com/Effect-TS/effect/pull/12058)).
