- `cluster`: a message over the size limit (`serialization_max_buffer_size`, 16 MiB by default)
  fails its call with the error that names the limit. The sender took it for an unavailable runner
  and sent the request again, so the call failed with `AlreadyProcessingMessage` or never ended.
  A stored (`Persisted`) request that is too large to send to its runner no longer fails a
  `discard` call: the runner reads it from storage.
