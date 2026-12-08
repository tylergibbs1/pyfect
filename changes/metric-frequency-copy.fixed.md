- `metric.frequency`: a `FrequencyState` read with `value()` or a snapshot keeps the counts it
  was read with; it was the series' live dict, which later updates changed and which a read on
  one thread could see change size under another's update
  ([Effect-TS/effect#11012](https://github.com/Effect-TS/effect/pull/11012)).
