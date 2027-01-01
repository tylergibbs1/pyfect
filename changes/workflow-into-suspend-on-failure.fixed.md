- `workflow`: under `SuspendOnFailure`, an activity that fails inside `DurableDeferred.into` now
  keeps its execution suspended until `resume`, as a failed activity elsewhere does. The suspended
  result had no cause and was not marked as failed, so the next deferred or timer to complete ran the
  activity again ([Effect-TS/effect#12305](https://github.com/Effect-TS/effect/pull/12305)).
