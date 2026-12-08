- The libSQL client sends `SqlClientService.batch` as one SDK `batch` (a local database runs it
  in one `BEGIN IMMEDIATE` transaction on its thread, a remote server gets one Hrana batch
  request), so a failing statement keeps nothing; a caller-owned SDK client without `batch`
  (`LibsqlSdkBatch`) runs the statements in a transaction of their own, as Effect 4.2's libSQL
  driver.
