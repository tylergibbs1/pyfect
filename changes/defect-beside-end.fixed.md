- Atoms, `http.multipart` and `PersistedQueue`: a stream that ends while one of its finalizers dies is
  a failure holding that defect. `atom.make` and `atom.pull` of a stream showed it as a success, a
  multipart body cut off by it failed with a parse error alone, and a retry schedule that died as it
  ended counted as ended.
