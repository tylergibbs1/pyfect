- Cluster entities: the client and server spans of a call are both named `Cart/get`, which is also
  their `rpc.method`, and carry the attribute `effect.cluster.entity.type`; the server's has
  `effect.cluster.entity.id` too
  ([Effect-TS/effect#11375](https://github.com/Effect-TS/effect/pull/11375)). They were named
  `Cart.client.get` and `Cart.get`, with `rpc.method` `get` and the attributes `entity.type` and
  `entity.id`: update dashboards and alerts that filter on those. An entity's own `span_attributes`
  cannot override the type and the id.
