- `cluster`: a request sent to an entity just as the idle reaper wakes is delivered, no longer
  interrupted by the reaper stopping the entity it was admitted to. A message is admitted in
  the same step that finds the running entity, the reaper checks again that an entity is idle
  as it removes it, and a closing entity no longer drops its successor's place in
  `active_entity_count` or in shard interruption
  ([Effect-TS/effect#11074](https://github.com/Effect-TS/effect/pull/11074)).
