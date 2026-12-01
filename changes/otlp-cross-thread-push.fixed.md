- **An OTLP exporter no longer loses or strands what overlapping runs on other threads push.**
  On free-threaded Python, a log or span pushed while another thread exported could be lost. On
  any build, one pushed just as an export or a flush stopped the export interval could wait,
  with no interval running, until a later push, a flush or a clean close. And with a custom
  `Clock`, a push could raise a `TypeError` if another thread's push ended the 60-second pause
  while it read the clock. Now each item the exporter keeps goes in one batch, the interval
  starts again for an item pushed as it stops, and ending a pause neither raises nor ends a
  newer one. An item pushed just as a pause starts may be dropped, or kept and sent later.
  Runs on one thread behave as before.
