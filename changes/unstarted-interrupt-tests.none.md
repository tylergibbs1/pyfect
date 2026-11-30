- Tests only: pyfect already cancels a deferred fiber start when the interrupt comes first
  (Effect #10819); they cover each way a start waits.
