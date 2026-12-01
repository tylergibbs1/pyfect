- Tests only: a shared test server's driver is imported with the test's hang alarm stopped,
  as its start runs. On a busy runner a cold import of `pytds` outlasted a 0.3 s alarm.
