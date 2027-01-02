"""The host's ``ChildProcessSpawner`` on ``subprocess`` (the counterpart of
Effect's ``NodeChildProcessSpawner``).

``Popen`` starts each process on a worker thread; a thread per process
waits for its exit and a thread per output pipe reads on demand (see
``_pipes``), resuming fibers through their scheduler, so fibers never block
and the spawner works under ``run_blocking`` and asyncio alike. The working
directory is checked and resolved through ``FileSystem`` and ``Path``.
Pipelines are spawned one command at a time, the chosen output of each
streamed into the chosen input of the next. The scope a command is spawned
in kills it when it closes (see ``_child``).
"""

from __future__ import annotations

import errno
import os
import signal
import socket
import subprocess
from collections.abc import Callable, Generator
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Never

from pyfect import _batch_files
from pyfect import sink as sink_
from pyfect import stream as stream_
from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect._fiber_all import await_all
from pyfect.deferred import Deferred
from pyfect.duration import Input as DurationInput
from pyfect.duration import from_input_unsafe
from pyfect.effect import die, fail, gen, succeed, suspend, sync, try_, try_blocking
from pyfect.file_system import FileSystem, FileSystemService
from pyfect.layer import Layer
from pyfect.layer import effect as layer_effect
from pyfect.path import Path, PathService
from pyfect.platform_error import (
    PlatformError,
    bad_argument,
    from_exception,
    system_error,
    tag_of,
)
from pyfect.process._child import Child, command_line, exit_code_of, status_of
from pyfect.process._command import (
    AdditionalFd,
    Command,
    CommandOptions,
    CommandOutput,
    DuplexFd,
    InputFd,
    OutputFd,
    PipedCommand,
    PipeFrom,
    StandardCommand,
    flatten_command,
    with_options,
)
from pyfect.process._encoding import encode
from pyfect.process._handle import ChildProcessHandle, ExitStatus, ProcessId, Reref
from pyfect.process._pipes import Reader, Writer
from pyfect.process._spawner import ChildProcessSpawner, ChildProcessSpawnerService
from pyfect.process.command_line import Word
from pyfect.redacted import Redacted
from pyfect.redacted import value as reveal
from pyfect.scheduler import CurrentScheduler
from pyfect.scope import Scope, acquire_release
from pyfect.sink import Sink
from pyfect.stream import Stream

type _InputSink = Sink[None, bytes, Never, PlatformError]
type _StdinSink = Sink[None, bytes | str, Never, PlatformError]
type _Output = Stream[bytes, PlatformError]
type _OutputSink = Sink[bytes, bytes, Never, PlatformError]


@dataclass(frozen=True, slots=True)
class SpawnOptions:
    """The process options a command's options resolve to on a platform."""

    detached: bool
    shell: bool | str
    windows_hide: bool


def build_spawn_options(options: CommandOptions, platform: str) -> SpawnOptions:
    """Detached by default except on Windows (``"win32"``), and the window
    hidden unless detached."""
    detached = options.detached if options.detached is not None else platform != "win32"
    windows_hide = options.windows_hide if options.windows_hide is not None else not detached
    return SpawnOptions(detached=detached, shell=options.shell, windows_hide=windows_hide)


@dataclass(frozen=True, slots=True)
class _Spawnable:
    """A command ``_spawnable`` cleared for this platform, with its options;
    ``_popen`` starts nothing else."""

    command: StandardCommand
    options: SpawnOptions


def _spawnable(command: StandardCommand) -> Effect[_Spawnable]:
    """``command`` cleared to start, or Node's ``spawn EINVAL`` for a batch
    file without ``shell``: Node throws it synchronously, inside Effect's
    ``Effect.callback``, so Effect's spawner dies with it."""
    platform = _batch_files.current_platform()
    if _batch_files.refuses_batch_file(
        command.command, shell=command.options.shell, platform=platform
    ):
        return die(
            OSError(
                errno.EINVAL,
                "spawn EINVAL: a .bat or .cmd file runs only with shell=True",
                command.command,
            )
        )
    return succeed(_Spawnable(command, build_spawn_options(command.options, platform)))


def _unwrap(word: Word) -> str:
    return reveal(word) if isinstance(word, Redacted) else word


def _argv(command: StandardCommand, shell: bool | str) -> list[str] | str:
    """Node's ``shell`` option: the command is the whole script, run by the
    shell (a command with arguments never gets here, see ``_invalid``). On
    Windows that is a command line passed verbatim, as Node's
    ``windowsVerbatimArguments`` does: as a list, ``subprocess`` would escape
    the script's quotes and ``cmd.exe`` could not read it."""
    if shell is False:
        return [command.command, *map(_unwrap, command.args)]
    if os.name == "nt":
        program = shell if isinstance(shell, str) else os.environ.get("COMSPEC", "cmd.exe")
        return f'"{program}" /d /s /c "{command.command}"'
    return [shell if isinstance(shell, str) else "/bin/sh", "-c", command.command]


def _invalid(command: StandardCommand) -> str | None:
    """Why the command cannot be spawned, as Effect's spawner checks first:
    ``shell`` with arguments, or a NUL character (refused here, as Node's
    own error would show the value)."""
    if command.options.shell is not False and command.args:
        return (
            "The shell option cannot be combined with arguments;"
            " pass the whole script as the command"
        )
    if "\0" in command.command:
        return "The command contains a NUL character"
    for index, arg in enumerate(command.args):
        if "\0" in _unwrap(arg):
            return f"Argument {index + 1} contains a NUL character"
    for name, value in (command.options.env or {}).items():
        if value is not None and "\0" in _unwrap(value):
            return f"The environment variable {name} contains a NUL character"
    for fd, option in _descriptors(command.options):
        if isinstance(option, int) and option < 0:
            name = _STDIO_NAMES.get(fd, f"fd{fd}")
            return f"Invalid {name} file descriptor: {option}"
    return None


_STDIO_NAMES = {0: "stdin", 1: "stdout", 2: "stderr"}


def _descriptors(options: CommandOptions) -> list[tuple[int, object]]:
    """Each descriptor of the child with its option, by number."""
    return [
        (0, options.stdin.stream),
        (1, options.stdout),
        (2, options.stderr),
        *options.additional_fds.items(),
    ]


def _check_inherited(options: CommandOptions) -> None:
    """Raise the ``OSError`` (``EBADF``) of a descriptor given to inherit
    that the parent does not have open, before anything starts: in the
    child, between fork and exec, it would surface as no ``OSError``."""
    for _, option in _descriptors(options):
        if isinstance(option, int):
            os.fstat(option)


def _environment(options: CommandOptions) -> dict[str, str] | None:
    if options.env is None:
        return None
    env: dict[str, str] = dict(os.environ) if options.extend_env else {}
    for name, value in options.env.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = _unwrap(value)
    return env


class _Pipes:
    """The pipes of one spawn: the child's ends, closed in the parent once
    it has started, and the parent's readers and writers."""

    __slots__ = (
        "child",
        "child_fds",
        "extra",
        "inputs",
        "line",
        "outputs",
        "stderr",
        "stdin",
        "stdout",
    )

    def __init__(self, line: str) -> None:
        self.line = line
        self.stdin: int | None = None
        self.stdout: int | None = None
        self.stderr: int | None = None
        self.extra: dict[int, int] = {}
        self.child_fds: list[int] = []
        self.child: Child | None = None
        self.inputs: dict[int, Writer] = {}
        self.outputs: dict[int, Reader] = {}

    def _error(self, fd: int, method: str, syscall: str) -> Callable[[Exception], PlatformError]:
        """A pipe's error as Effect's Node platform reports it (``handleErrnoException``):
        tagged by its ``errno``, with the system call that failed and no description."""
        name = _STDIO_NAMES.get(fd, f"fd{fd}")
        line = self.line

        def error(cause: Exception) -> PlatformError:
            system = isinstance(cause, OSError)
            return system_error(
                tag_of(cause) if system else "Unknown",
                module="ChildProcess",
                method=f"{method}({name})",
                syscall=syscall if system else None,
                path_or_descriptor=line,
                cause=cause,
            )

        return error

    def input(self, fd: int) -> int:
        read, write = os.pipe()
        self.child_fds.append(read)
        self.inputs[fd] = Writer(write, self._error(fd, "from_writable", "write"))
        return read

    def output(self, fd: int) -> int:
        read, write = os.pipe()
        self.child_fds.append(write)
        self.outputs[fd] = Reader(read, self._error(fd, "from_readable", "read"))
        return write

    def duplex(self, fd: int) -> int:
        """A socket pair: the parent reads and writes its end, and ending
        the writer shuts down only its write side."""
        parent, child = socket.socketpair()
        parent_fd, child_fd = parent.detach(), child.detach()
        self.child_fds.append(child_fd)
        reader = Reader(os.dup(parent_fd), self._error(fd, "from_readable", "read"))
        self.outputs[fd] = reader
        self.inputs[fd] = Writer(
            parent_fd,
            self._error(fd, "from_writable", "write"),
            half_close=True,
            on_failed=reader.fail,
        )
        return child_fd

    @classmethod
    def open(cls, options: CommandOptions, line: str, forwarded: Forwarded) -> _Pipes:
        """The pipes of ``options``; ``forwarded`` is the output a pipeline
        reads of this command, so standard output or error it does not read
        and has no sink for goes to ``/dev/null``."""
        pipes = cls(line)
        pipes.stdin = _stdio(options.stdin.stream, lambda: pipes.input(0))
        pipes.stdout = _stdio(_unread(options.stdout, 1, forwarded), lambda: pipes.output(1))
        pipes.stderr = _stdio(_unread(options.stderr, 2, forwarded), lambda: pipes.output(2))
        floor = max(options.additional_fds, default=2) + 1
        for fd, config in sorted(options.additional_fds.items()):
            match config:
                case InputFd():
                    child_end = pipes.input(fd)
                case OutputFd():
                    child_end = pipes.output(fd)
                case DuplexFd():
                    child_end = pipes.duplex(fd)
                case int():
                    # A copy of the parent's descriptor, closed once the child
                    # has started: the parent's own stays open.
                    pipes.extra[fd] = _above_copy(config, floor)
                    pipes.child_fds.append(pipes.extra[fd])
                    continue
            moved = _above(child_end, floor)
            pipes.child_fds[pipes.child_fds.index(child_end)] = moved
            pipes.extra[fd] = moved
        return pipes

    def started(self) -> None:
        fds, self.child_fds = self.child_fds, []
        for fd in fds:
            os.close(fd)

    def exited(self) -> None:
        """The child's ``on_exit``: destroy stdin, as Node does before it reports the exit
        (a write still in progress fails)."""
        stdin = self.inputs.get(0)
        if stdin is not None:
            stdin.destroy()

    def release(self) -> None:
        """Close the pipes, so unread output can no longer be read. An
        ``unref``-ed child keeps them until it exits, and its output after."""
        if self.child is not None and not self.child.referenced:
            self.child.after_exit(self.close)
            return
        closed = RuntimeError("The scope of the command was closed before its output was read")
        for reader in self.outputs.values():
            reader.destroy(closed)
        self.close()

    def close(self) -> None:
        self.started()
        for writer in self.inputs.values():
            writer.end()
        for reader in self.outputs.values():
            reader.close()


def _stdio(option: object, pipe: Callable[[], int]) -> int | None:
    """What ``Popen`` takes for a standard stream: a stream or sink option
    is a pipe."""
    match option:
        case "inherit":
            return None
        case "ignore":
            return subprocess.DEVNULL
        case int():
            return option
        case _:
            return pipe()


type Forwarded = int | Literal["all"] | None
"""The output of a pipeline's command that the next command reads: a
descriptor, ``"all"`` (standard output and error), or ``None`` for the last
command, whose outputs the pipeline's handle gives."""


def _discarded(forwarded: Forwarded, fd: int) -> bool:
    """Whether output ``fd`` of a command is read by nothing downstream."""
    if forwarded is None:
        return False
    return fd > 2 if forwarded == "all" else fd != forwarded


def _unread(option: CommandOutput, fd: int, forwarded: Forwarded) -> CommandOutput:
    """A piped standard output or error that nothing reads goes to
    ``/dev/null``, so a full pipe cannot stop the command."""
    return "ignore" if option == "pipe" and _discarded(forwarded, fd) else option


def _dup_fds(fds: dict[int, int]) -> Callable[[], None]:
    """Run in the child between fork and exec: put each pipe end at its
    descriptor number. The sources were moved above every target in the
    parent, so this only calls ``dup2``."""
    pairs = tuple(fds.items())

    def place() -> None:
        for target, source in pairs:
            os.dup2(source, target)

    return place


def _above_copy(fd: int, floor: int) -> int:
    """A close-on-exec copy of ``fd`` numbered from ``floor`` up."""
    import fcntl

    return fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, floor)


def _above(fd: int, floor: int) -> int:
    """``fd`` moved to a number from ``floor`` up (still close-on-exec)."""
    import fcntl

    if fd >= floor:
        return fd
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, floor)
    os.close(fd)
    return moved


def _popen(spawnable: _Spawnable, cwd: str | None, pipes: _Pipes) -> subprocess.Popen[bytes]:
    """Start the process (on a worker thread); the parent's copies of the
    child's pipe ends close either way."""
    command, spawn_options = spawnable.command, spawnable.options
    flags = 0
    if os.name == "nt":
        flags |= subprocess.CREATE_NO_WINDOW if spawn_options.windows_hide else 0
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP if spawn_options.detached else 0
    try:
        return subprocess.Popen(
            _argv(command, spawn_options.shell),
            stdin=pipes.stdin,
            stdout=pipes.stdout,
            stderr=pipes.stderr,
            cwd=cwd,
            env=_environment(command.options),
            start_new_session=spawn_options.detached and os.name != "nt",
            creationflags=flags,
            close_fds=not pipes.extra,
            # Only dup2 calls run between fork and exec, so the threads
            # running elsewhere cannot leave the child waiting on a lock.
            preexec_fn=_dup_fds(pipes.extra) if pipes.extra else None,  # noqa: PLW1509
        )
    finally:
        pipes.started()


@dataclass(frozen=True, slots=True)
class _Pipeline:
    """Shared by the commands of a pipeline (a single command has one of
    its own): a failed input stream or output sink of any command fails it,
    and its success waits for the ``feeders``, the sinks fed an output no
    command reads."""

    failure: Deferred[Never, PlatformError] = field(default_factory=Deferred[Never, PlatformError])
    feeders: list[Fiber[Any, Any]] = field(default_factory=list[Fiber[Any, Any]])

    def feed(self, reader: Reader, sink: _OutputSink) -> Effect[None, Never, Scope]:
        """Run ``sink`` on the output ``reader`` reads, in the background,
        then drop the rest, so the command cannot wait on a full pipe."""
        return (
            reader.stream.run(sink)
            .catch_cause(self.failure.fail_cause)
            .ensuring(sync(reader.discard))
            .fork_scoped(start_immediately=True)
            .map(self.feeders.append)
        )

    def settle(
        self, status: Effect[ExitStatus, PlatformError]
    ) -> Effect[Effect[ExitStatus, PlatformError]]:
        """The pipeline's status, decided once: a later failure cannot change
        one already given. A failure is given without waiting for the
        feeders."""

        def decided(status: ExitStatus) -> Effect[ExitStatus, PlatformError]:
            return self.failure.wait() if self.failure.is_done_unsafe() else succeed(status)

        fed = status.tap(lambda _: suspend(lambda: await_all(self.feeders)))
        return self.failure.wait().race_first(fed).flat_map(decided).cached()


def _wire(
    child: Child, pipes: _Pipes, pipeline: _Pipeline, forwarded: Forwarded
) -> Generator[Effect[Any, Never, Scope], Any, ChildProcessHandle]:
    """The handle of a started child: its pipes as streams and sinks, the
    given input streams forked into the scope. An output ``forwarded`` says
    no command reads is dropped, or fed to its sink in the background."""
    options = child.command.options
    input_failure = pipeline.failure

    def feed(stream: Stream[bytes, PlatformError], sink: _InputSink) -> Effect[Any, Never, Scope]:
        # Started at once: the exit is seen whenever its thread sets it, so a
        # feed left for a later turn could find the exit already decided. Node
        # hears no exit before the forked feed has run up to its first wait.
        return (
            stream.tap_error(input_failure.fail)
            .run(sink)
            .ignore()
            .fork_scoped(start_immediately=True)
        )

    writer = pipes.inputs.get(0)
    encoding = options.stdin.encoding
    stdin: _StdinSink = (
        sink_.drain
        if writer is None
        else writer.text_sink(
            lambda text: encode(text, encoding), end_on_done=options.stdin.end_on_done
        )
    )
    if not isinstance(options.stdin.stream, (str, int)):
        yield from feed(options.stdin.stream, stdin)
    output_streams: dict[int, _Output] = {}

    def output(fd: int, option: CommandOutput) -> Generator[Effect[Any, Never, Scope], Any]:
        reader = pipes.outputs.get(fd)
        if reader is not None and _discarded(forwarded, fd):
            if isinstance(option, (str, int)):
                reader.discard()
            else:
                yield from pipeline.feed(reader, option)
            return
        output_streams[fd] = _output_stream(reader, option)

    yield from output(1, options.stdout)
    yield from output(2, options.stderr)
    stdout = output_streams.pop(1, stream_.empty)
    stderr = output_streams.pop(2, stream_.empty)

    input_sinks: dict[int, _InputSink] = {}
    for fd, config in options.additional_fds.items():
        match config:
            case InputFd():
                input_sinks[fd] = pipes.inputs[fd].sink(end_on_done=True)
                if config.stream is not None:
                    yield from feed(config.stream, input_sinks[fd])
            case OutputFd():
                yield from output(fd, config.sink or "pipe")
            case DuplexFd():
                yield from output(fd, config.sink or "pipe")
                input_sinks[fd] = pipes.inputs[fd].sink(end_on_done=True)
                if config.stream is not None:
                    yield from feed(config.stream, input_sinks[fd])
            case int():
                pass

    def exit_status(code: int) -> Effect[ExitStatus, PlatformError]:
        # A failed input stream cut the child's input short, so its failure
        # wins over the exit status.
        if input_failure.is_done_unsafe():
            return input_failure.wait()
        return succeed(status_of(code))

    status = child.wait_exit().race_first(input_failure.wait()).flat_map(exit_status)

    def kill(
        *, kill_signal: signal.Signals | None = None, force_kill_after: DurationInput | None = None
    ) -> Effect[None, PlatformError]:
        timeout = None if force_kill_after is None else from_input_unsafe(force_kill_after)
        return child.terminate(kill_signal, timeout)

    def reref() -> None:
        child.referenced = True

    def unref() -> Reref:
        child.referenced = False
        return sync(reref)

    return ChildProcessHandle(
        pid=ProcessId(child.pid),
        exit_code=status.flat_map(lambda status: exit_code_of(status, child.command_line)),
        exit_status=status,
        is_running=sync(lambda: not child.exited()),
        kill=kill,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        all=stdout.merge(stderr),
        get_input_fd=lambda fd: input_sinks.get(fd, sink_.drain),
        get_output_fd=lambda fd: output_streams.get(fd, stream_.empty),
        unref=sync(unref),
    )


class _Spawner:
    __slots__ = ("_fs", "_path")

    def __init__(self, fs: FileSystemService, path: PathService) -> None:
        self._fs = fs
        self._path = path

    def spawn(self, command: Command) -> Effect[ChildProcessHandle, PlatformError, Scope]:
        match command:
            case StandardCommand():
                return gen(lambda: self._standard(command, _Pipeline(), None))
            case PipedCommand():
                return gen(lambda: self._pipeline(command))

    def _cwd(self, options: CommandOptions) -> Effect[str | None, PlatformError]:
        cwd = options.cwd
        if cwd is None:
            return succeed(None)
        return self._fs.access(cwd).map(lambda _: self._path.resolve(cwd))

    def _standard(
        self, command: StandardCommand, pipeline: _Pipeline, forwarded: Forwarded
    ) -> Generator[Effect[Any, PlatformError, Scope], Any, ChildProcessHandle]:
        invalid = _invalid(command)
        if invalid is not None:
            return (
                yield from fail(
                    bad_argument(module="ChildProcess", method="spawn", description=invalid)
                )
            )
        cwd = yield from self._cwd(command.options)
        spawnable = yield from _spawnable(command)
        line = command_line((command,))
        yield from try_(
            lambda: _check_inherited(command.options),
            lambda error: from_exception(
                error, module="ChildProcess", method="spawn", path_or_descriptor=line
            ),
        )
        pipes = yield from acquire_release(
            sync(lambda: _Pipes.open(command.options, line, forwarded)),
            lambda p, _: sync(p.release),
        )
        scheduler = yield from CurrentScheduler()
        child = yield from acquire_release(
            try_blocking(
                lambda: Child(
                    command,
                    _popen(spawnable, cwd, pipes),
                    line,
                    scheduler=scheduler,
                    on_exit=pipes.exited,
                ),
                lambda error: from_exception(
                    error, module="ChildProcess", method="spawn", path_or_descriptor=line
                ),
            ).tap(lambda c: sync(c.handed_over)),
            lambda c, _: c.release(),
        )
        pipes.child = child
        return (yield from _wire(child, pipes, pipeline, forwarded))

    def _pipeline(
        self, command: PipedCommand
    ) -> Generator[Effect[Any, PlatformError, Scope], Any, ChildProcessHandle]:
        flat = flatten_command(command)
        root, *rest = flat.commands
        state = _Pipeline()
        forwarded: list[Forwarded] = [_source_fd(pipe.from_) for pipe in flat.pipe_options]
        forwarded.append(None)  # The last command's outputs are the pipeline's.
        handles = [(yield from self._standard(root, state, forwarded[0]))]
        for index, (next_command, pipe) in enumerate(zip(rest, flat.pipe_options, strict=True)):
            source = _source(handles[-1], pipe.from_)
            if pipe.to == "stdin":
                stdin = replace(next_command.options.stdin, stream=source)
                wired = with_options(next_command, stdin=stdin)
            else:
                fds: dict[int, AdditionalFd] = {**next_command.options.additional_fds}
                existing = fds.get(pipe.to)
                fds[pipe.to] = (
                    DuplexFd(source, existing.sink)
                    if isinstance(existing, DuplexFd)
                    else InputFd(source)
                )
                wired = with_options(next_command, additional_fds=fds)
            handles.append((yield from self._standard(wired, state, forwarded[index + 1])))
        last = handles[-1]
        status = yield from state.settle(last.exit_status)
        last_line = command_line((flat.commands[-1],))

        def kill(
            *,
            kill_signal: signal.Signals | None = None,
            force_kill_after: DurationInput | None = None,
        ) -> Effect[None, PlatformError]:
            def each():
                for handle in reversed(handles):
                    yield from handle.kill(
                        kill_signal=kill_signal, force_kill_after=force_kill_after
                    ).ignore()

            return gen(each)

        def unref():
            rerefs: list[Reref] = []
            for handle in handles:
                reref = yield from handle.unref
                rerefs.append(reref)

            def reref_all():
                for reref in reversed(rerefs):
                    yield from reref

            return gen(reref_all)

        return ChildProcessHandle(
            pid=last.pid,
            exit_code=status.flat_map(lambda status: exit_code_of(status, last_line)),
            exit_status=status,
            is_running=last.is_running,
            kill=kill,
            stdin=handles[0].stdin,
            stdout=last.stdout,
            stderr=last.stderr,
            all=last.all,
            get_input_fd=last.get_input_fd,
            get_output_fd=last.get_output_fd,
            unref=gen(unref),
        )


def _output_stream(reader: Reader | None, option: CommandOutput) -> _Output:
    raw: _Output = stream_.empty if reader is None else reader.stream
    return raw if isinstance(option, (str, int)) else raw.transduce(option)


def _source_fd(from_: PipeFrom) -> int | Literal["all"]:
    match from_:
        case "stdout":
            return 1
        case "stderr":
            return 2
        case "all" | int():
            return from_


def _source(handle: ChildProcessHandle, from_: PipeFrom) -> _Output:
    match from_:
        case "stdout":
            return handle.stdout
        case "stderr":
            return handle.stderr
        case "all":
            return handle.all
        case int():
            return handle.get_output_fd(from_)


def _make():
    fs = yield from FileSystem()
    path = yield from Path()
    return ChildProcessSpawnerService(_Spawner(fs, path).spawn)


layer: Layer[ChildProcessSpawner, Never, FileSystem | Path] = layer_effect(
    ChildProcessSpawner, gen(_make)
)
"""The host's child processes; needs ``FileSystem`` and ``Path``
(``platform.layer`` provides all three)."""
