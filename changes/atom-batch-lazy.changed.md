- `atom.batch` no longer rebuilds an atom that nobody observes: it stays stale until it is next
  read, as it does outside a batch. A function atom (`atom.fn`, `atom.fn_sync`) written in the
  batch still runs when the batch ends. Mount an atom that must be rebuilt at once, or read it
  after the batch ([Effect-TS/effect#12000](https://github.com/Effect-TS/effect/pull/12000)).
