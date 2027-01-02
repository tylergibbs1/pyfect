- `cluster.message_storage`: a storage must implement `requests_for_address`
  ([Effect-TS/effect#10885](https://github.com/Effect-TS/effect/pull/10885)). It was an optional
  extra, and a shared child workflow on a storage without it woke only the parent that started it.
  Every storage pyfect ships has it; add it to your own `StorageBase` or `EncodedStorage`. The
  `RequestsForAddress` protocol and `MessageStorageService.lists_requests` are gone.
