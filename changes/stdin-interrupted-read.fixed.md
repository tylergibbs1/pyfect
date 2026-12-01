- `Stdio.stdin` no longer loses input when a read is interrupted, such as by a timeout. The
  worker thread still took the next chunk, but it was dropped, and the next read waited for
  more. Now the next read of the same `sys.stdin` gets it, or the end of input or the error.
  While a read is unfinished, later reads of that `sys.stdin` share it instead of each taking
  another thread, so a custom `sys.stdin` that allows parallel reads now gets them one at a
  time. Code that reads `sys.stdin` itself, or a child process that inherits it,
  still can't get what an interrupted read took.
