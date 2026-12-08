- `eventlog.event_log`: `EventLogService.replay(groups=...)` runs the registered handlers over
  the journal, or only over the events of `groups`, to rebuild a projection without writing
  anything: entries are compacted, applied in id order with no conflicts, under the journal
  lock and in one `HandlerTransaction`, skipping compactors that cover events outside `groups`.
  `layer(schema, handlers, replay=True)` replays before the layer is ready, for projections
  that start empty (Effect 4.2's `EventLog.replay`). `EventJournalService.external_changes`
  lets a journal whose storage other processes share announce the entries they commit: the
  log invalidates their reactivity keys once without running their handlers, and does not
  invalidate them again when a remote echoes them (Effect's `EventJournal.externalChanges`).
