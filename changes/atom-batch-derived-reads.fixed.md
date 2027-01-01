- `atom.batch`: a read or write inside the batch now sees the changes made earlier in it through any
  number of derived atoms. Only an atom that reads a changed one directly was up to date; one further
  down gave its value from before the batch, `registry.update` computed from that old value, and a
  value written to it was lost when the batch ended
  ([Effect-TS/effect#12324](https://github.com/Effect-TS/effect/pull/12324)).
