- A `HashRing` with a `base_weight` below 5 places inputs and shards on its lightest nodes: a node
  whose `weight * base_weight` rounded to zero was on the ring and got nothing, and a ring of only
  such nodes answered `None`. Rings of the default `base_weight`, a cluster's among them, are
  unchanged ([Effect-TS/effect#11900](https://github.com/Effect-TS/effect/pull/11900)).
