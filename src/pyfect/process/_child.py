"""A spawned child process: its exit, its signals, and how it is killed
(the process-group handling of Effect's ``NodeChildProcessSpawner``).

A detached child (the default on POSIX) leads a process group of its own,
and killing it signals the whole group. Without ``force_kill_after``, a kill
waits for the leader to exit with no time limit, then gives the rest of the
group up to a second; with it, ``SIGKILL`` follows after that long and the
group gets a final second. Waits poll the group on the scheduler's
real-time timers, never on the ``Clock``.

A process is signalled by its numeric id, and a group by its leader's, which another
process or group can have once the leader has been reaped and its group is empty. So a
reaped leader is never signalled, and the group is signalled, or else probed, as soon as
its leader is reaped: once found empty (nothing can join it again) it is left alone.

As in Node, where the exit handler destroys ``stdin`` before anything hears of the exit, a
child's ``on_exit`` runs once, before any of its methods reports the exit: in a task of the
scheduler it was spawned on, or in the first call that sees the exit before that task runs.
The exit is seen only once the spawn has handed the child over (``handed_over``), as Node's
``exit`` event comes after the ``spawn`` event Effect resumes on: a child gone before its
spawn returned still takes a write made right after the spawn.
"""

from __future__ import annotations

import contextlib
import errno
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable

from pyfect._core import Effect
from pyfect.duration import Duration, millis
from pyfect.effect import callback, fail, gen, succeed, suspend, sync, try_
from pyfect.platform_error import PlatformError, from_exception, system_error
from pyfect.process._command import StandardCommand
from pyfect.process._handle import ExitCode, Exited, ExitStatus, Signaled
from pyfect.process._os import Latch
from pyfect.process.command_line import Format, display
from pyfect.scheduler import Cancel, CurrentScheduler, LoopClosedError, Scheduler

GROUP_GRACE = millis(1000)
"""How long the rest of a process group gets to exit after its leader."""

_POLL = millis(10)

_SIGKILL: signal.Signals = getattr(signal, "SIGKILL", signal.SIGTERM)


class Child:
    """A started process, watched by a thread that waits for its exit."""

    __slots__ = (
        "_exit",
        "_group_empty",
        "_handed_over",
        "_on_exit",
        "_on_exit_lock",
        "command",
        "command_line",
        "pid",
        "popen",
        "referenced",
    )

    def __init__(
        self,
        command: StandardCommand,
        popen: subprocess.Popen[bytes],
        command_line: str,
        *,
        scheduler: Scheduler,
        on_exit: Callable[[], None],
    ) -> None:
        self.command = command
        self.popen = popen
        self.pid = popen.pid
        self.command_line = command_line
        self.referenced = True
        self._on_exit: Callable[[], None] | None = on_exit
        self._on_exit_lock = threading.Lock()
        self._exit: Latch[int] = Latch(waits_for="event")
        self._handed_over = threading.Event()
        self._group_empty = False
        threading.Thread(
            target=self._watch, args=(scheduler,), name="pyfect-process-exit", daemon=True
        ).start()

    # --- state ------------------------------------------------------------------

    def returncode(self) -> int | None:
        """``subprocess``'s code once the leader has exited (``-N`` for
        signal ``N``)."""
        code = self._exit.get()
        if code is None:
            return None
        return self._seen(code[0])

    def exited(self) -> bool:
        return self.returncode() is not None

    def after_exit(self, callback: Callable[[], None]) -> None:
        """Call ``callback`` once the leader has exited (now if it has)."""

        def call() -> None:
            self._seen(None)
            callback()

        self._exit.on_set(call)

    def wait_exit(self) -> Effect[int]:
        return self._exit.wait().map(self._seen)

    def _seen[A](self, value: A) -> A:
        """``value``, once ``on_exit`` has run."""
        with self._on_exit_lock:
            on_exit, self._on_exit = self._on_exit, None
            if on_exit is not None:
                on_exit()
        return value

    def _leads_group(self) -> bool:
        """The child was started in a process group of its own."""
        return os.name != "nt" and self.command.options.detached is not False

    def _reaped(self) -> bool:
        """The leader's id is no longer its own, maybe before its exit is seen."""
        return self._group_empty or self.popen.returncode is not None

    def owns_group(self) -> bool:
        """A non-detached leader shares its parent's group, so once it has
        exited there is no group of its own left."""
        return self._leads_group() or (os.name != "nt" and not self._reaped())

    def alive(self) -> bool:
        """The leader has not exited, or a member of its group still
        exists."""
        if not self.exited():
            return True
        if not self.owns_group():
            return False
        try:
            return self._kill_group(0)
        except PermissionError:
            # macOS answers EPERM while the group's remaining members are
            # zombies.
            return True
        except OSError:
            return False

    def handed_over(self) -> None:
        """The spawn has handed the child to its fiber: from now on its exit is seen."""
        self._handed_over.set()

    def _watch(self, scheduler: Scheduler) -> None:
        code = self.popen.wait()
        if self._leads_group():
            # Best effort, as Node's exit listener: a failed leader takes its
            # group with it, and any other only finds out whether it is empty.
            stop = self.command.options.kill_signal or signal.SIGTERM
            with contextlib.suppress(OSError):
                self._kill_group(stop if code > 0 else 0)
        self._handed_over.wait()
        self._exit.set(code)
        # A run that has ended leaves ``on_exit`` to the first call that sees the exit.
        with contextlib.suppress(LoopClosedError):
            scheduler.schedule(lambda: self._seen(None))

    # --- signals ----------------------------------------------------------------

    def _kill_group(self, sig: int) -> bool:
        """Signal the leader's group (``0`` probes it). ``False``, once it has been found
        empty without signalling, if there is no such group."""
        if self._group_empty:
            return False
        try:
            os.killpg(self.pid, sig)
        except ProcessLookupError:
            # A child that is not detached never led one, and may be alive.
            self._group_empty = self._leads_group()
            return False
        return True

    def _signal_process(self, sig: signal.Signals) -> None:
        if self.exited() or self._reaped():
            raise ProcessLookupError(errno.ESRCH, "Failed to kill child process")
        os.kill(self.pid, sig)

    def _signal_group(self, sig: signal.Signals) -> None:
        if self.owns_group():
            try:
                if self._kill_group(sig):
                    return
            except OSError as error:
                # Only zombies remain in an exited leader's group.
                if self.exited() and error.errno == errno.EPERM:
                    return
        self._signal_process(sig)

    def signal(self, sig: signal.Signals) -> Effect[None, PlatformError]:
        return try_(lambda: self._signal_group(sig), self._error("kill"))

    def _error(self, method: str) -> Callable[[Exception], PlatformError]:
        return lambda error: from_exception(
            error, module="ChildProcess", method=method, path_or_descriptor=self.command_line
        )

    def _await_group(self, timeout: Duration) -> Effect[None]:
        """Wait, at most ``timeout``, for the leader and its group to be
        gone, polling on the scheduler's real-time timers."""

        def start(scheduler: Scheduler) -> Effect[None]:
            def register(resume: Callable[[Effect[None]], None]) -> Effect[None]:
                deadline = time.monotonic() + timeout.to_seconds()
                polling = _GroupPoll(self, scheduler, resume, deadline)
                polling.poll()
                return sync(polling.stop)

            return callback(register)

        return CurrentScheduler().flat_map(start)

    def terminate(
        self, kill_signal: signal.Signals | None, force_kill_after: Duration | None
    ) -> Effect[None, PlatformError]:
        def body():
            yield from self.signal(kill_signal or signal.SIGTERM)
            if force_kill_after is None:
                yield from self.wait_exit()
                yield from self._await_group(GROUP_GRACE)
            else:
                yield from self._await_group(force_kill_after)
                if self.alive():
                    yield from self.signal(_SIGKILL)
                    yield from self._await_group(GROUP_GRACE)
            yield from self.wait_exit()

        return gen(body)

    def release(self) -> Effect[None]:
        """What the scope does when it closes (Effect's release of the
        spawn): kill a referenced process, and the group of an exited one
        unless a successful non-detached leader left none."""
        options = self.command.options

        def kill() -> Effect[None]:
            return self.terminate(options.kill_signal, options.force_kill_after).ignore()

        def decide() -> Effect[None]:
            code = self.returncode()
            if code is None:
                return kill() if self.referenced else succeed(None)
            if code > 0:
                return kill()
            if self.referenced and os.name != "nt" and options.detached is not False:
                return kill()
            return succeed(None)

        return suspend(decide)


def status_of(code: int) -> ExitStatus:
    """The ``ExitStatus`` of a ``Popen.returncode``: a negative one is the signal that ended
    the process."""
    if code >= 0:
        return Exited(ExitCode(code))
    try:
        return Signaled(signal.Signals(-code))
    except ValueError:
        return Signaled(-code)


def exit_code_of(status: ExitStatus, command_line: str) -> Effect[ExitCode, PlatformError]:
    """``exit_code`` of a process that ended with ``status``: it fails for a signal."""
    match status:
        case Exited(code=code):
            return succeed(code)
        case Signaled(signal=ended_by):
            name = ended_by.name if isinstance(ended_by, signal.Signals) else f"signal {ended_by}"
            return fail(
                system_error(
                    "Unknown",
                    module="ChildProcess",
                    method="exit_code",
                    description=f"Process interrupted due to receipt of signal: '{name}'",
                    path_or_descriptor=command_line,
                )
            )


class _GroupPoll:
    """``_await_group``'s polling until the group is gone or time is up.
    The pending timer is dropped once it fires or is stopped: it holds
    ``poll``, so keeping it would be a cycle."""

    __slots__ = ("child", "deadline", "pending", "resume", "scheduler")

    def __init__(
        self,
        child: Child,
        scheduler: Scheduler,
        resume: Callable[[Effect[None]], None],
        deadline: float,
    ) -> None:
        self.child = child
        self.scheduler = scheduler
        self.resume = resume
        self.deadline = deadline
        self.pending: Cancel | None = None

    def poll(self) -> None:
        self.pending = None
        if time.monotonic() >= self.deadline or not self.child.alive():
            self.resume(succeed(None))
        else:
            self.pending = self.scheduler.call_later(_POLL, self.poll)

    def stop(self) -> None:
        cancel, self.pending = self.pending, None
        if cancel is not None:
            cancel()


def command_line(commands: tuple[StandardCommand, ...]) -> str:
    """How errors name a pipeline: each command as ``command_line.display``
    shows it (quoted for the host, ``Redacted`` arguments masked, control
    characters escaped), joined by `` | ``."""
    form: Format = "windows" if os.name == "nt" else "posix"
    return " | ".join(display([c.command, *c.args], format=form) for c in commands)
