- Tests only: the guard for a dripped request head counts the bytes searched instead of timing
  them, and a guard may no longer measure growth over a step below 8
  (`tests/test_growth_checks.py`), so it catches its bug by its own check.
