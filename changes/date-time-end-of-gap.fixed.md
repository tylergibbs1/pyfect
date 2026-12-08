- `date_time.end_of(dt, unit)` no longer lands past a DST gap that skips the end of the unit:
  it gives the last millisecond before the gap, as Effect 4.2.1 does, where it used to give an
  instant on the next day or hour (`end_of` on 30 March 1919 in `America/Toronto`, whose clocks
  went from 23:30 to 00:30, was 00:59:59.999 on 31 March).
