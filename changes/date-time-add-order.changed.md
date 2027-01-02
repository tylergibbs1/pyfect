- `date_time.add` and `date_time.subtract` apply years and months before weeks and days, and clamp to
  the last day of the month once for years and months together, as Effect's do
  (Effect-TS/effect@fc6df68ba2): January 29 2024 plus one month and one day is March 1, where it was
  February 29. For the old order, add the days in a first call and the months in a second.
