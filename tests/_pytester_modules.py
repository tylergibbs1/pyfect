"""Puts ``sys.modules`` back after a pytester test without ever emptying it, as pytest's own
``SysModulesSnapshot`` does: other threads import meanwhile (``tests/test_pytester_modules.py``)."""

import sys
from collections.abc import Callable

from _pytest import pytester


class _SysModulesSnapshot:
    def __init__(self, preserve: Callable[[str], bool] | None = None) -> None:
        self._preserve = preserve
        self._saved = dict(sys.modules)

    def restore(self) -> None:
        if self._preserve is not None:
            self._saved.update({k: m for k, m in dict(sys.modules).items() if self._preserve(k)})
        sys.modules.update(self._saved)
        for name in dict(sys.modules).keys() - self._saved.keys():
            sys.modules.pop(name, None)


pytester.SysModulesSnapshot = _SysModulesSnapshot
