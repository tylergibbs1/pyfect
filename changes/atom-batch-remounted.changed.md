- In `atom.batch` an observed atom's finalizers run when the batch ends, as the atom is rebuilt,
  no longer as soon as a dependency changes, so an atom it mounts stays mounted meanwhile. Do not
  count on a finalizer having run before the batch ends
  ([Effect-TS/effect#12276](https://github.com/Effect-TS/effect/pull/12276)).
