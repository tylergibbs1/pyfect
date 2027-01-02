"""The refreshes of cached keys under way, shared by ``Cache`` and ``ScopedCache``."""

from __future__ import annotations

from collections.abc import Hashable


class Refreshes[K: Hashable]:
    """Which running refreshes may still cache their outcome. Kept apart from the
    entries: a refresh caches it after its key was evicted, but not after the key was
    invalidated. Call every method holding the cache's lock."""

    __slots__ = ("_running",)

    def __init__(self) -> None:
        self._running: dict[K, set[object]] = {}

    def start(self, key: K, refresh: object) -> None:
        self._running.setdefault(key, set()).add(refresh)

    def finish(self, key: K, refresh: object) -> bool:
        """``False`` when ``key`` was invalidated after ``refresh`` started."""
        running = self._running.get(key)
        if running is None or refresh not in running:
            return False
        running.remove(refresh)
        if not running:
            del self._running[key]
        return True

    def invalidate(self, key: K) -> None:
        self._running.pop(key, None)

    def invalidate_all(self) -> None:
        self._running.clear()


__all__ = ["Refreshes"]
