- A child workflow that several parents await now wakes all of them when it completes, in memory
  and on a cluster. Only the parent that started it was woken, and the others stayed suspended. In
  memory, the parents are also woken when one of the child's finalizers dies.
  `SqlMessageStorage` gets a migration, `0007_address_index`. A custom storage should implement
  `message_storage.RequestsForAddress`: without it, a child on a cluster still wakes only the
  parent that started it. During a rolling upgrade, a 0.7.0 runner also wakes only that parent.
  On MySQL, saving a request in a transaction that began before its duplicate was committed now
  gives the duplicate instead of failing (Effect #10885).
