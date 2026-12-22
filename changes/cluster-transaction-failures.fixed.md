- `cluster`: a persisted `WithTransaction` request survives a database that fails while its
  transaction begins or commits, and a persisted reply survives a storage outage. A failed `BEGIN`
  was saved as the request's reply, an interrupt, for good, though its handler had not run; after a
  retryable error (a locked SQLite file, a lost connection) the request now runs again, and after
  any other the entity is rebuilt first or, with `disable_fatal_defects=True`, the error is the
  reply. A reply that storage refused for about a second was dropped, so its caller waited for good;
  it is now saved once storage is back. And with `disable_fatal_defects=True`, a failed commit or
  rollback no longer rebuilds the whole entity: after a commit that found the database busy or lost
  its connection only its own request runs again, one that broke a deferred constraint is the reply
  (it ran again for good), and a handler's typed failure is the reply even when the rollback fails
  (Effect-TS/effect#11708).
