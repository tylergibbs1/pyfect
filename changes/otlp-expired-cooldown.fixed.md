- **An OTLP exporter's 60-second pause after a failed export ends on time.** Shutdown and a late
  failure still counted it as on after the 60 seconds, until a push or an export ended it. So
  closing the exporter then skipped its final export (a metrics snapshot was lost) and didn't
  wait for exports in flight. An export sent before the pause that failed after it neither
  started a new pause nor logged its warning. Now shutdown exports and waits, and a late failure
  starts a new 60-second pause, which drops what is pushed during it, as any pause does. Nothing
  changes during the 60 seconds. Effect's #10887 makes the same two changes.
