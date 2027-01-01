"""pytester puts ``sys.modules`` back after a test by clearing it and filling it again. A thread
that imported something in between found no ``os`` and no ``sys``, built new ones and failed on
their missing attributes (flakes-nightly, 2026-12-26)."""

import sys
from types import FrameType, ModuleType

import pytest
from _pytest import pytester


def test_putting_the_modules_back_never_leaves_one_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "replaced", before := ModuleType("replaced"))
    monkeypatch.setitem(sys.modules, "removed", before)
    monkeypatch.setitem(sys.modules, "preserved", before)
    monkeypatch.delitem(sys.modules, "added", raising=False)
    snapshot = pytester.SysModulesSnapshot(preserve=lambda name: name == "preserved")
    after = ModuleType("after")
    sys.modules.update(replaced=after, preserved=after, added=after)
    del sys.modules["removed"]
    missing: list[str] = []

    def at_each_line(frame: FrameType, event: str, arg: object):
        missing.extend({"os", "sys", "replaced", "preserved"} - sys.modules.keys())
        return at_each_line

    traced = sys.gettrace()
    sys.settrace(at_each_line)
    try:
        snapshot.restore()
    finally:
        sys.settrace(traced)
    assert missing == []
    assert sys.modules["replaced"] is before and sys.modules["removed"] is before
    assert sys.modules["preserved"] is after
    assert "added" not in sys.modules
