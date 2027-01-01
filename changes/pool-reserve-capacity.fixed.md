- `Pool.reserve` no longer leaves borrowers waiting while the pool is below `max`. A borrower that
  came after the reserved item's lease had closed waited until the reservation ended, as did those
  already queued when the item was reserved. Reserving an item that is shared, or invalidating a
  reserved one, no longer opens more items than the pool needs
  ([Effect-TS/effect#12614](https://github.com/Effect-TS/effect/pull/12614)).
