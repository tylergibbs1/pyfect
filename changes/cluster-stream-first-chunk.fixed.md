- `cluster`: a persisted streaming RPC no longer hangs when the runner saves the first chunk before
  it listens for the request's replies. A fast database could answer that quickly; the chunk was
  then never sent to the caller, nor acknowledged, and the stream waited for good.
