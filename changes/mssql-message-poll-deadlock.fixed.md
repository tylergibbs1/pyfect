- `cluster`: on SQL Server, a runner's poll for messages no longer deadlocks with saving a reply. The
  two locked a request's row and its index entries in opposite orders, so SQL Server ended one of
  them, and delivery waited for a later poll. A poll now passes over a message another transaction has
  locked, which the next one takes, and no longer locks other runners' messages
  ([Effect-TS/effect#12211](https://github.com/Effect-TS/effect/pull/12211)).
