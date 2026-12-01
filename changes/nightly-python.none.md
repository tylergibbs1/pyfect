- CI only: the mutation and guard jobs run on the CPython 3.13.18 they install. Their plain
  `uv run` replaced it with the runner's 3.14.4, and `tests/test_ci_workflows.py` now fails a
  job that does.
