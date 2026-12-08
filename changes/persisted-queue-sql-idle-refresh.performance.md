- The SQL `PersistedQueueStore` schedules no lock refreshes while it holds no claimed elements,
  so an idle store no longer wakes every `lock_refresh_interval`; refreshes resume, on the same
  fixed cadence, when a poll claims work, as in Effect 4.2.1.
