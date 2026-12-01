- Tests only: the httpx client's decoding tests measure their peak memory after a first
  request. That request's imports traced 16 MiB in a process with no bytecode cache, over the
  8 MiB bound.
