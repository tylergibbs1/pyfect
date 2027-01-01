- `PubSub.shutdown` interrupts the publishes that are waiting for room, as its documentation says.
  They returned `True`, though no subscriber could receive their messages. A fiber observer that
  raises while `shutdown` interrupts the fibers that wait no longer leaves the others waiting
  ([Effect-TS/effect#12343](https://github.com/Effect-TS/effect/pull/12343)).
