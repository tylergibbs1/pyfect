- Cluster's entity resource map completes a lookup in the step it succeeds, so interrupting the
  only caller waiting on a value that is already resolved no longer detaches the entry and
  leaves its scope (and the entity's finalizers) unclosed when the map closes, as Effect 4.2.1's
  `ResourceMap`.
