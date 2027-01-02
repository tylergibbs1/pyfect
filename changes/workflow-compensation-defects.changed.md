- Workflows: a compensation or finalizer that dies is recorded in the execution's result, next to
  the failure it followed
  ([Effect-TS/effect#10818](https://github.com/Effect-TS/effect/pull/10818)), so `execute` and
  `poll` give both. The defect escaped the workflow and the failure was lost. Annotate the workflow
  with `CaptureDefects` `False` to let it escape as before. Results stored by 0.7 are read as they
  are.
