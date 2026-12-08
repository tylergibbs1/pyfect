- On PostgreSQL, `SqlEventJournal`'s `with_lock` (the lock `EventLog` replays under) now takes the
  journal's writer lock too, so a write on another connection waits for a running replay instead
  of committing in the middle of it, as Effect 4.2.1 does.
