"""Every thread's frames, where reading them is safe.

On a free-threaded build it is not: ``sys._current_frames()`` stops the other threads only while
it makes its dict, so a thread runs again, pushing and popping frames, while its reader follows
``f_back`` (a CI run of 3.14.10t segfaulted there). ``current_frames()`` gives ``None`` there, so
pyright has every caller say what it does without them. The build decides, not whether the GIL
is on: importing an extension can turn the GIL on at any time.

CPython 3.14 before 3.14.8 has ``sys._current_frames()`` make a frame object for the running
frame of every thread of every interpreter, from the calling interpreter's allocator; the
subinterpreter later frees it into its own heap (python/cpython#158364). There
``current_frames()`` reads nothing while a pyfect subinterpreter runs code, and
``interpreter_pool`` runs all of its subinterpreter code inside ``running_subinterpreter()``.
``tests/test_current_frames_guard.py`` keeps every other ``sys._current_frames()`` out.
"""

import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from types import FrameType
from typing import final

_READS_EVERY_INTERPRETER = (3, 14) <= sys.version_info < (3, 14, 8)


class _Running:
    """How many threads run code in a pyfect subinterpreter now."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.count = 0


_running = _Running()


@contextmanager
def running_subinterpreter() -> Generator[None]:
    """Around code this thread runs in a subinterpreter: creating, calling, destroying it."""
    with _running.lock:
        _running.count += 1
    try:
        yield
    finally:
        with _running.lock:
            _running.count -= 1


def free_threaded() -> bool:
    """Whether this is a free-threaded build of Python, with its GIL on or off."""
    import sysconfig  # only for who asks: ``import pyfect`` doesn't

    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


@final
class current_frames:
    """``with current_frames() as frames``: ``None`` on a free-threaded build; else
    ``sys._current_frames()`` as the caller would read it, its own thread at the caller's
    frame; only the caller's own thread where reading the others now would corrupt a running
    subinterpreter.

    The block's end empties the dict. The caller's frame is in it, so one left in a local
    would be a cycle, keeping what every thread's frames hold until a garbage collection."""

    __slots__ = ("_frames",)

    def __enter__(self) -> dict[int, FrameType] | None:
        self._frames: dict[int, FrameType] = {}
        if free_threaded():
            return None
        if not _READS_EVERY_INTERPRETER:
            self._frames = sys._current_frames()  # pyright: ignore[reportPrivateUsage]
        else:
            with _running.lock:
                if not _running.count:
                    self._frames = sys._current_frames()  # pyright: ignore[reportPrivateUsage]
        self._frames[threading.get_ident()] = sys._getframe(1)  # pyright: ignore[reportPrivateUsage]
        return self._frames

    def __exit__(self, *_: object) -> None:
        self._frames.clear()
