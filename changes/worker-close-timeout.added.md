- `workers.worker.CloseTimeout` (also `workers.CloseTimeout`), from Effect #10990: a reference
  to how long a closing worker may take to exit before `python_worker` kills it, 5 seconds by
  default. Provide it where the worker is run or its pool is built. When none is provided,
  `python_worker.CLOSE_TIMEOUT` is still used, and still read when the worker closes.
