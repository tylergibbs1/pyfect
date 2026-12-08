- A pipeline no longer hangs when an earlier command fills an output that is not piped to the
  next one: such an output is dropped, or fed to the sink given for it in the background. A
  failure of that sink, or of an input stream of any command in the pipeline, fails the
  pipeline's `exit_code` unless its status was already given; success waits for those sinks
  ([Effect-TS/effect#11009](https://github.com/Effect-TS/effect/pull/11009)).
