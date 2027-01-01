- `cluster`: a persisted streaming request can run again after `Sharding.reset` or `clear_replies`
  with SQL message storage. Its chunks stayed stored, so the request was not delivered again, and
  saving the first chunk of a new run would have failed with a `UniqueViolation`. A reset now
  deletes the chunks and their acknowledgements with the final reply
  ([Effect-TS/effect#12350](https://github.com/Effect-TS/effect/pull/12350)).
