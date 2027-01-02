- `EventLogService(...)` without `replay=`, which warned since 0.7.10 and whose `replay()` died:
  the argument is required, so a missing one is a `TypeError` (and a pyright error) where the
  service is built. Pass `replay=lambda groups: ...`; a service that cannot rebuild projections
  passes one that fails or dies with its own reason.
