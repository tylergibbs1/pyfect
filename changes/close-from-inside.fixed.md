- `Logger.batched`: a flush that closes the scope owning the logger no longer hangs. The close
  interrupted the flush and waited for it, while the flush waited for the close. Nor does a cluster
  entity that closes its runner's scope while it is being built.
