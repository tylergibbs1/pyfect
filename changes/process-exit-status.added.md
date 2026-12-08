- `ChildProcessHandle.exit_status`: how the process ended, `process.Exited(code)` or
  `process.Signaled(signal)`, where `exit_code` fails for a signal. A handle built without one
  reads `exit_code` as `Exited`. `stdin`, `stdout`, `stderr` and `additional_fds` values also
  take an open descriptor (`int`) the child gets directly; a negative one fails with
  `BadArgument` and one that is not open with the `PlatformError` of the spawn (Effect 4.2's
  [33352ec](https://github.com/Effect-TS/effect/commit/33352ec0f0f2cff780066525e13ce717c1677fe0)).
