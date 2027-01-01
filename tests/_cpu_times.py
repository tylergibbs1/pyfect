"""How long each thread ran and waited for a CPU, from the kernel (Linux): what tells a thread
that is parked from one that is only slow."""

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CpuTime:
    """Seconds a thread ran, and waited runnable for a CPU, since it started. A call that
    blocks does neither; a busy thread the host starves of CPU waits in the run queue."""

    ran: float
    waited: float

    @property
    def wanted(self) -> float:
        return self.ran + self.waited


def cpu_times(threads: Iterable[threading.Thread]) -> dict[int, CpuTime]:
    """Each live thread's, by ident, where it can be read (Linux's ``schedstat``)."""
    times: dict[int, CpuTime] = {}
    for thread in threads:
        try:
            stat = Path(f"/proc/self/task/{thread.native_id}/schedstat").read_text()
        except OSError:
            continue
        if thread.ident is not None:
            ran, waited = stat.split()[:2]
            times[thread.ident] = CpuTime(int(ran) / 1e9, int(waited) / 1e9)
    return times
