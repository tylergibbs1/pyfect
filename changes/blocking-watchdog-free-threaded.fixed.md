- On free-threaded Python, `PYFECT_WARN_BLOCKING` could crash the process, since its watchdog
  reads frames that other threads are running. It now gives no warnings there, even with
  `PYTHON_GIL=1`: `import pyfect` prints a line saying the option is not available, and a
  standard (GIL) build still finds blocking steps.
