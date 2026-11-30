- When a shard moves to another runner, a workflow waiting on an activity its old runner will not
  start hands off as soon as that runner's running activities finish. It used to hold the shard
  until `entity_termination_timeout` (Effect #10908).
