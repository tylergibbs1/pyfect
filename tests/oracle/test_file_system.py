"""Ports of Effect's ``FileSystem.test-utils.ts`` (the suite every platform's
file system runs) and ``NodeFileSystem.test.ts``, against
``file_system.layer``.

Each test's docstring is the Effect test title; an ``it.each`` title is one
parametrized test. Errors name pyfect's methods (``read_file`` where Effect
says ``readFile``). The ``text.txt`` fixture is written to a temporary
directory.

Omitted, with the reason:

- ``rejects stream chunkSize $chunkSize with bytesToRead $bytesToRead`` and
  ``readAlloc(1.5 | NaN | Infinity)``: sizes are ``int``; pyright rejects
  fractions, ``NaN`` and infinities at the call.
- ``NodeFileSystem precision`` (``$method rejects an unsafe position before
  writing``, ``writeAll stops when a partial write advances beyond the safe
  integer limit``, ``$method preserves oversized byte counts``, ``rejects
  unsafe mode metadata``, ``preserves metadata above MAX_SAFE_INTEGER``,
  ``interprets signed identifiers as unsigned 64-bit``, ``preserves numeric
  ownership metadata``, ``omits missing optional metadata``): they mock
  ``node:fs`` to reach JavaScript's 2**53 number limit; Python integers are
  exact, and ``tests/test_platform.py`` pins the unsigned reading of
  device numbers.
"""

import errno
import os
import sys
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, cast

import pytest
from _fifo import open_fifo
from _os_calls import OsCalls

import pyfect as fx
from pyfect import file_system, glob, ignore_file, stream, testing
from pyfect import path_filter as pf
from pyfect.file_system import (
    Create,
    DirectoryEntry,
    FileInfo,
    FileSystem,
    FileSystemService,
    LiveFileSystem,
    OpenFlag,
    WatchBackend,
    WatchEvent,
)
from pyfect.path_filter import PathMatcher
from pyfect.platform_error import (
    AlreadyExists,
    BadArgument,
    BadResource,
    NotFound,
    PlatformError,
)
from pyfect.result import Ok
from pyfect.testing import Services

fs_layer = testing.layer_fixture(file_system.layer)

TEXT = "lorem ipsum dolar sit amet\n"


@pytest.fixture(scope="module")
def text_file(tmp_path_factory: pytest.TempPathFactory) -> str:
    path = tmp_path_factory.mktemp("fixtures") / "text.txt"
    path.write_text(TEXT)
    return str(path)


def _fs() -> fx.Effect[FileSystemService, Any, FileSystem]:
    return FileSystem()


def _text(eff: fx.Effect[bytes | None, PlatformError]) -> fx.Effect[str, Any]:
    return eff.flat_map(fx.from_optional).map(bytes.decode)


def _posix(path: str) -> str:
    return path.replace("\\", "/")


@testing.effect
def test_read_file(fs_layer: Services[FileSystem], text_file: str):
    """readFile"""
    fs = yield from _fs()
    data = yield from fs.read_file(text_file)
    assert data.decode().strip() == "lorem ipsum dolar sit amet"


@testing.effect
def test_make_temp_directory(fs_layer: Services[FileSystem]):
    """makeTempDirectory"""
    fs = yield from _fs()

    @fx.fn
    def make():
        directory = yield from fs.make_temp_directory()
        assert (yield from fs.stat(directory)).type == "Directory"
        return directory

    directory = yield from fx.scoped(make())
    assert (yield from fs.stat(directory)).type == "Directory"
    yield from fs.remove(directory, recursive=True)


@testing.effect
def test_make_temp_directory_scoped(fs_layer: Services[FileSystem]):
    """makeTempDirectoryScoped"""
    fs = yield from _fs()

    @fx.fn
    def make():
        directory = yield from fs.make_temp_directory_scoped()
        assert (yield from fs.stat(directory)).type == "Directory"
        return directory

    directory = yield from fx.scoped(make())
    error = yield from fs.stat(directory).flip()
    assert isinstance(error.reason, NotFound)


@testing.effect
def test_lstat_does_not_follow_symbolic_links(fs_layer: Services[FileSystem]):
    """lstat does not follow symbolic links"""
    fs = yield from _fs()
    directory = yield from fs.make_temp_directory_scoped()
    link = f"{directory}/link"
    yield from fs.write_file_string(f"{directory}/target", "")
    yield from fs.symlink(f"{directory}/target", link)
    assert (yield from fs.stat(link)).type == "File"
    assert (yield from fs.lstat(link)).type == "SymbolicLink"


@testing.effect
def test_access_on_a_writable_directory(fs_layer: Services[FileSystem]):
    """access on a writable directory"""
    fs = yield from _fs()
    directory = yield from fs.make_temp_directory_scoped()
    yield from fs.access(directory, writable=True)


@testing.effect
def test_make_temp_file_scoped_cleans_up(fs_layer: Services[FileSystem]):
    """makeTempFileScoped cleans up"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()

    @fx.fn
    def make():
        file = yield from fs.make_temp_file_scoped(directory=root)
        directory = os.path.dirname(file)
        assert directory
        assert (yield from fs.stat(directory)).type == "Directory"
        return file, directory

    file, directory = yield from fx.scoped(make())
    assert isinstance((yield from fs.stat(file).flip()).reason, NotFound)
    assert isinstance((yield from fs.stat(directory).flip()).reason, NotFound)


@testing.effect
def test_truncate(fs_layer: Services[FileSystem]):
    """truncate"""
    fs = yield from _fs()
    file = yield from fs.make_temp_file()
    yield from fs.write_file(file, b"hello world")
    assert (yield from fs.read_file_string(file)) == "hello world"

    yield from fs.truncate(file, 5)
    assert (yield from fs.read_file_string(file)) == "hello"

    yield from fs.truncate(file)
    assert (yield from fs.read_file_string(file)) == ""
    yield from fs.remove(os.path.dirname(file), recursive=True)


@testing.effect
def test_write_file_with_r_plus_overwrites_without_truncating(fs_layer: Services[FileSystem]):
    """writeFile with r+ overwrites without truncating"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    yield from fs.write_file_string(path, "abcdef")
    yield from fs.write_file_string(path, "xy", flag="r+")
    assert (yield from fs.read_file_string(path)) == "xycdef"


@testing.effect
def test_write_file_with_empty_data_honors_the_flag(fs_layer: Services[FileSystem]):
    """writeFile with empty data honors the flag"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()

    yield from fs.write_file_string(path, "abc")
    yield from fs.write_file_string(path, "")
    assert (yield from fs.read_file_string(path)) == ""

    yield from fs.write_file_string(path, "abc")
    yield from fs.write_file_string(path, "", flag="r+")
    assert (yield from fs.read_file_string(path)) == "abc"


@testing.effect
def test_write_file_with_r_rejects_writes(fs_layer: Services[FileSystem]):
    """writeFile with r rejects writes"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()

    error = yield from fs.write_file_string(path, "data", flag="r").flip()

    assert not isinstance(error.reason, BadArgument)
    assert error.reason.method == "write_file"
    assert error.reason.path_or_descriptor == path
    assert (yield from fs.read_file_string(path)) == ""


@testing.effect
def test_write_file_with_a_appends(fs_layer: Services[FileSystem]):
    """writeFile with a appends"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    yield from fs.write_file_string(path, "abc")
    yield from fs.write_file_string(path, "def", flag="a")
    assert (yield from fs.read_file_string(path)) == "abcdef"


@testing.effect
def test_write_file_with_wx_exclusively_creates(fs_layer: Services[FileSystem]):
    """writeFile with wx exclusively creates"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    path = f"{root}/file.txt"

    yield from fs.write_file_string(path, "first", flag="wx")
    yield from fs.write_file_string(path, "second", flag="wx").flip()

    assert (yield from fs.read_file_string(path)) == "first"


@testing.effect
def test_copy_with_overwrite_false_preserves_an_existing_destination(
    fs_layer: Services[FileSystem],
):
    """copy with overwrite false preserves an existing destination"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    source = f"{root}/source.txt"
    destination = f"{root}/destination.txt"
    yield from fs.write_file_string(source, "source")
    yield from fs.write_file_string(destination, "destination")

    result = yield from fs.copy(source, destination, overwrite=False).result()

    if isinstance(result, fx.Err):
        assert isinstance(result.error.reason, AlreadyExists)
        assert result.error.reason.method == "copy"
        assert result.error.reason.path_or_descriptor == source
    assert (yield from fs.read_file_string(source)) == "source"
    assert (yield from fs.read_file_string(destination)) == "destination"


@testing.effect
def test_should_track_the_cursor_position_when_reading(
    fs_layer: Services[FileSystem], text_file: str
):
    """should track the cursor position when reading"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)

    assert (yield from _text(file.read_alloc(5))) == "lorem"
    yield from file.seek(7, "current")
    assert (yield from _text(file.read_alloc(5))) == "dolar"
    yield from file.seek(1, "current")
    assert (yield from _text(file.read_alloc(8))) == "sit amet"
    yield from file.seek(0, "start")
    assert (yield from _text(file.read_alloc(11))) == "lorem ipsum"

    chunks = yield from fs.stream(text_file, offset=6, bytes_to_read=5).run_collect()
    assert b"".join(chunks).decode() == "ipsum"


@testing.effect
def test_should_return_a_numeric_byte_count_when_reading(
    fs_layer: Services[FileSystem], text_file: str
):
    """should return a numeric byte count when reading"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    buffer = bytearray(5)

    assert (yield from file.read(buffer)) == 5
    assert buffer.decode() == "lorem"


@testing.effect
def test_should_read_from_a_backwards_seek(fs_layer: Services[FileSystem], text_file: str):
    """should read from a backwards seek"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)

    assert (yield from _text(file.read_alloc(5))) == "lorem"
    yield from file.seek(-3, "current")
    assert (yield from _text(file.read_alloc(3))) == "rem"


@pytest.mark.parametrize(
    ("offset", "whence"), [(-1, "start"), (-3, "start"), (-6, "current"), (-8, "current")]
)
@testing.effect
def test_should_reject_seeks_before_the_start_of_the_file(
    fs_layer: Services[FileSystem],
    text_file: str,
    offset: int,
    whence: Literal["start", "current"],
):
    """should reject seeks before the start of the file ($offset from $from)"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    buffer = bytearray(5)
    assert (yield from file.read(buffer)) == 5
    assert buffer.decode() == "lorem"

    error = yield from file.seek(offset, whence).flip()
    assert isinstance(error.reason, BadArgument)
    assert (error.reason.module, error.reason.method) == ("FileSystem", "seek")

    assert (yield from file.seek(0, "current")) == 5
    assert (yield from file.read(buffer)) == 5
    assert buffer.decode() == " ipsu"
    assert (yield from file.seek(0, "current")) == 10

    assert (yield from file.seek(-10, "current")) == 0
    assert (yield from file.read(buffer)) == 5
    assert buffer.decode() == "lorem"


@pytest.mark.parametrize("size", [-1, int(sys.float_info.max)], ids=["-1", "MAX_VALUE"])
@testing.effect
def test_read_alloc_fails_with_bad_argument_without_moving_the_cursor(
    fs_layer: Services[FileSystem], text_file: str, size: int
):
    """readAlloc(%s) fails with BadArgument without moving the cursor"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    assert (yield from _text(file.read_alloc(6))) == "lorem "

    error = yield from file.read_alloc(size).flip()
    position = yield from file.seek(0, "current")
    following = yield from _text(file.read_alloc(5))

    assert position == 6
    assert following == "ipsum"
    assert isinstance(error.reason, BadArgument)
    assert (error.reason.module, error.reason.method) == ("FileSystem", "read_alloc")


@testing.effect
def test_read_alloc_0_returns_none_without_moving_the_cursor(
    fs_layer: Services[FileSystem], text_file: str
):
    """readAlloc(0) returns None without moving the cursor"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    assert (yield from _text(file.read_alloc(6))) == "lorem "

    assert (yield from file.read_alloc(0)) is None
    assert (yield from file.seek(0, "current")) == 6
    assert (yield from _text(file.read_alloc(5))) == "ipsum"


@testing.effect
def test_should_read_sequentially_without_an_intervening_seek(
    fs_layer: Services[FileSystem], text_file: str
):
    """should read sequentially without an intervening seek"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    assert (yield from _text(file.read_alloc(5))) == "lorem"
    assert (yield from _text(file.read_alloc(6))) == " ipsum"


@testing.effect
def test_should_track_the_cursor_position_when_writing(fs_layer: Services[FileSystem]):
    """should track the cursor position when writing"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="w+")

    assert (yield from file.write(b"lorem ipsum")) == 11
    yield from file.write(b" ")
    yield from file.write(b"dolor sit amet")
    assert (yield from fs.read_file_string(path)) == "lorem ipsum dolor sit amet"

    yield from file.seek(-4, "current")
    yield from file.write(b"hello world")
    assert (yield from fs.read_file_string(path)) == "lorem ipsum dolor sit hello world"

    yield from file.seek(6, "start")
    yield from file.write(b"blabl")
    assert (yield from fs.read_file_string(path)) == "lorem blabl dolor sit hello world"


@pytest.mark.parametrize("method", ["write", "write_all"])
@testing.effect
def test_writes_a_buffer_view_at_the_cursor_after_a_backward_seek(
    fs_layer: Services[FileSystem], method: Literal["write", "write_all"]
):
    """%s writes a buffer view at the cursor after a backward seek"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="w+")
    yield from file.write_all(b"abcdefghij")
    yield from file.seek(-7, "current")
    # A view into a larger buffer, as Effect's ``subarray``: the files take any buffer.
    view = cast("bytes", memoryview(b"__XYZ12_")[2:7])
    yield from (file.write(view) if method == "write" else file.write_all(view))

    assert (yield from fs.read_file_string(path)) == "abcXYZ12ij"
    assert (yield from file.seek(0, "current")) == 8
    assert (yield from file.stat()).size == 10


@testing.effect
def test_should_maintain_a_read_cursor_in_append_mode(fs_layer: Services[FileSystem]):
    """should maintain a read cursor in append mode"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="a+")

    yield from file.write(b"foo")
    yield from file.seek(0, "start")
    yield from file.write(b"bar")
    assert (yield from fs.read_file_string(path)) == "foobar"

    assert (yield from _text(file.read_alloc(3))) == "foo"
    yield from file.write(b"baz")
    assert (yield from fs.read_file_string(path)) == "foobarbaz"
    assert (yield from _text(file.read_alloc(6))) == "barbaz"


@testing.effect
def test_should_restore_the_read_cursor_after_an_append_write(fs_layer: Services[FileSystem]):
    """should restore the read cursor after an append write"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="a+")

    yield from file.write(b"foo")
    yield from file.seek(0, "start")
    assert (yield from _text(file.read_alloc(1))) == "f"
    yield from file.write(b"bar")
    assert (yield from _text(file.read_alloc(2))) == "oo"


@testing.effect
def test_should_keep_the_current_cursor_if_truncating_doesnt_affect_it(
    fs_layer: Services[FileSystem],
):
    """should keep the current cursor if truncating doesn't affect it"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="w+")

    yield from file.write(b"lorem ipsum dolor sit amet")
    yield from file.seek(6, "start")
    yield from file.truncate(11)
    assert (yield from file.seek(0, "current")) == 6


@testing.effect
def test_should_update_the_current_cursor_if_truncating_affects_it(
    fs_layer: Services[FileSystem],
):
    """should update the current cursor if truncating affects it"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="w+")

    yield from file.write(b"lorem ipsum dolor sit amet")
    yield from file.truncate(11)
    assert (yield from file.seek(0, "current")) == 11


@testing.effect
def test_should_read_from_the_clamped_cursor_after_truncating(fs_layer: Services[FileSystem]):
    """should read from the clamped cursor after truncating"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="w+")

    yield from file.write(b"abcdefghij")
    yield from file.truncate(5)
    yield from fs.write_file(path, b"xyz", flag="a")
    assert (yield from _text(file.read_alloc(3))) == "xyz"


@testing.effect
def test_no_follow_rejects_symlinks_or_fails_explicitly_when_unsupported(
    fs_layer: Services[FileSystem],
):
    """noFollow rejects symlinks or fails explicitly when unsupported"""
    fs = yield from _fs()
    directory = yield from fs.make_temp_directory_scoped()
    path = f"{directory}/target"
    yield from fs.write_file_string(path, "target")
    supported = os.name != "nt"
    if supported:
        yield from fs.open(path, no_follow=True)
        yield from fs.symlink(path, f"{directory}/link")
    error = yield from fs.open(
        path if not supported else f"{directory}/link", no_follow=True
    ).flip()
    assert isinstance(error.reason, BadResource if supported else BadArgument)


@testing.effect
def test_concurrent_positional_reads_preserve_the_cursor(
    fs_layer: Services[FileSystem], text_file: str
):
    """concurrent positional reads preserve the cursor"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    yield from file.seek(6, "start")
    buffer = bytearray(5)
    count, allocated = yield from fx.all(
        file.read(buffer, position=12),
        _text(file.read_alloc(4, position=18)),
        concurrency="unbounded",
    )
    assert count == 5
    assert buffer.decode() == "dolar"
    assert allocated == "sit "
    assert (yield from _text(file.read_alloc(5))) == "ipsum"


@pytest.mark.parametrize("method", ["read", "read_alloc"])
@testing.effect
def test_rejects_a_negative_position(
    fs_layer: Services[FileSystem], text_file: str, method: Literal["read", "read_alloc"]
):
    """%s rejects a negative position"""
    fs = yield from _fs()
    file = yield from fs.open(text_file)
    attempt = (
        file.read(bytearray(1), position=-1).as_(None)
        if method == "read"
        else file.read_alloc(1, position=-1).as_(None)
    )
    error = yield from attempt.flip()
    assert isinstance(error.reason, BadArgument)
    assert error.reason.method == method


@testing.effect
def test_make_directory_requires_parents_unless_recursive(fs_layer: Services[FileSystem]):
    """makeDirectory requires parents unless recursive"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    directory = f"{root}/a/b"
    file = f"{root}/file"

    error = yield from fs.make_directory(directory).flip()
    assert isinstance(error.reason, NotFound)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("make_directory", directory)
    yield from fs.make_directory(directory, recursive=True)
    yield from fs.make_directory(directory, recursive=True)
    error = yield from fs.make_directory(directory).flip()
    assert isinstance(error.reason, AlreadyExists)
    assert error.reason.path_or_descriptor == directory

    yield from fs.write_file_string(file, "content")
    error = yield from fs.make_directory(file, recursive=True).flip()
    assert isinstance(error.reason, AlreadyExists)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("make_directory", file)


@testing.effect
def test_remove_requires_recursive_for_non_empty_directories_and_force_for_missing_paths(
    fs_layer: Services[FileSystem],
):
    """remove requires recursive for non-empty directories and force for missing paths

    Effect 4.1.7's title. Effect 4.2 renames it, as it removes empty directories, ported here,
    and tags the non-empty directory ``DirectoryNotEmpty``, which waits for 0.8.0
    (``tests/_effect_titles_080.py``, #11075); until then it is ``BadResource``."""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    directory = f"{root}/directory"
    file = f"{root}/file"
    yield from fs.make_directory(directory)
    yield from fs.write_file_string(f"{directory}/file", "content")
    yield from fs.write_file_string(file, "content")

    error = yield from fs.remove(directory).flip()
    assert isinstance(error.reason, BadResource)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("remove", directory)
    assert (yield from fs.read_file_string(f"{directory}/file")) == "content"
    yield from fs.remove(f"{directory}/", recursive=True)
    assert not (yield from fs.exists(directory))

    yield from fs.make_directory(directory)
    yield from fs.remove(directory)
    assert not (yield from fs.exists(directory))

    error = yield from fs.remove(directory).flip()
    assert isinstance(error.reason, NotFound)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("remove", directory)
    yield from fs.remove(directory, force=True)

    yield from fs.remove(f"{file}/").flip()
    assert (yield from fs.read_file_string(file)) == "content"


@testing.effect
def test_copy_duplicates_directory_trees_with_relative_symlinks_and_replaces_files_when_overwrite_is_true(  # noqa: E501
    fs_layer: Services[FileSystem],
):
    """copy duplicates directory trees with relative symlinks and replaces files when overwrite is true"""  # noqa: E501
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    source = f"{root}/source"
    destination = f"{root}/destination.txt"
    yield from fs.make_directory(f"{source}/nested", recursive=True)
    yield from fs.write_file_string(f"{source}/nested/file.txt", "source")
    yield from fs.symlink("file.txt", f"{source}/nested/link")
    yield from fs.write_file_string(destination, "destination")

    yield from fs.copy(source, f"{root}/copy/")
    yield from fs.copy(f"{source}/nested/file.txt", destination, overwrite=True)
    yield from fs.remove(source, recursive=True)

    assert (yield from fs.read_file_string(f"{root}/copy/nested/file.txt")) == "source"
    assert (yield from fs.read_link(f"{root}/copy/nested/link")) == "file.txt"
    assert (yield from fs.read_file_string(f"{root}/copy/nested/link")) == "source"
    assert (yield from fs.read_file_string(destination)) == "source"

    missing = f"{root}/missing"
    error = yield from fs.copy(missing, destination, overwrite=True).flip()
    assert isinstance(error.reason, NotFound)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("copy", missing)
    assert (yield from fs.read_file_string(destination)) == "source"


@testing.effect
def test_rename_moves_directories_and_replaces_existing_files(fs_layer: Services[FileSystem]):
    """rename moves directories and replaces existing files"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{root}/source")
    yield from fs.write_file_string(f"{root}/source/file.txt", "content")
    yield from fs.write_file_string(f"{root}/existing.txt", "existing")

    yield from fs.rename(f"{root}/source/", f"{root}/moved/")
    yield from fs.rename(f"{root}/moved/file.txt", f"{root}/existing.txt")

    assert not (yield from fs.exists(f"{root}/source"))
    assert not (yield from fs.exists(f"{root}/moved/file.txt"))
    assert (yield from fs.read_file_string(f"{root}/existing.txt")) == "content"

    missing = f"{root}/missing"
    error = yield from fs.rename(missing, f"{root}/existing.txt").flip()
    assert isinstance(error.reason, NotFound)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("rename", missing)
    assert (yield from fs.read_file_string(f"{root}/existing.txt")) == "content"


class _FlagCase(NamedTuple):
    flag: OpenFlag
    initial: str | None
    creates: bool
    readable: bool
    writable: bool
    expected: str


_FLAGS = [
    _FlagCase("r", "seed", False, True, False, "seed"),
    _FlagCase("r+", "seed", False, True, True, "xeed"),
    _FlagCase("w", "", True, False, True, "x"),
    _FlagCase("wx", None, True, False, True, "x"),
    _FlagCase("w+", "", True, True, True, "x"),
    _FlagCase("wx+", None, True, True, True, "x"),
    _FlagCase("a", "seed", True, False, True, "seedx"),
    _FlagCase("ax", None, True, False, True, "x"),
    _FlagCase("a+", "seed", True, True, True, "seedx"),
    _FlagCase("ax+", None, True, True, True, "x"),
]


@pytest.mark.parametrize("case", _FLAGS, ids=[case.flag for case in _FLAGS])
@testing.effect
def test_open_with_the_flag(fs_layer: Services[FileSystem], case: _FlagCase):
    """open with the $flag flag"""
    flag, initial, creates, readable, writable, expected = case
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    existing = f"{root}/existing"
    missing = f"{root}/missing"
    yield from fs.write_file_string(existing, "seed")

    if initial is None:
        error = yield from fs.open(existing, flag=flag).flip()
        assert isinstance(error.reason, AlreadyExists)
        assert (error.reason.method, error.reason.path_or_descriptor) == ("open", existing)
    if not creates:
        error = yield from fs.open(missing, flag=flag).flip()
        assert isinstance(error.reason, NotFound)
        assert (error.reason.method, error.reason.path_or_descriptor) == ("open", missing)

    path = missing if initial is None else existing
    file = yield from fs.open(path, flag=flag)
    assert (yield from fs.read_file_string(path)) == (initial or "")

    write = yield from file.write_all(b"x").result()
    assert isinstance(write, fx.Ok) == writable
    assert (yield from fs.read_file_string(path)) == expected

    yield from file.seek(0, "start")
    read = yield from file.read_alloc(1).result()
    assert isinstance(read, fx.Ok) == readable


@testing.effect
def test_normalizes_not_found_errors_for_missing_paths(fs_layer: Services[FileSystem]):
    """normalizes NotFound errors for missing paths"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    missing = f"{root}/missing"
    destination = f"{root}/destination"
    operations: dict[str, fx.Effect[object, PlatformError]] = {
        "access": fs.access(missing),
        "chmod": fs.chmod(missing, 0o600),
        "chown": fs.chown(missing, 0, 0),
        "copy": fs.copy(missing, destination),
        "copy_file": fs.copy_file(missing, destination),
        "link": fs.link(missing, destination),
        "read_directory": fs.read_directory(missing),
        "read_file": fs.read_file(missing),
        "read_link": fs.read_link(missing),
        "real_path": fs.real_path(missing),
        "stat": fs.stat(missing),
        "truncate": fs.truncate(missing),
    }
    for method, operation in operations.items():
        error = yield from operation.flip()
        assert isinstance(error.reason, NotFound), method
        assert (error.reason.method, error.reason.path_or_descriptor) == (method, missing)


@testing.effect
def test_reports_bad_resource_when_a_file_is_used_as_a_directory(fs_layer: Services[FileSystem]):
    """reports BadResource when a file is used as a directory"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    file = f"{root}/file"
    child = f"{file}/child"
    yield from fs.write_file_string(file, "content")

    cases: list[tuple[str, str, fx.Effect[object, PlatformError]]] = [
        ("read_directory", file, fs.read_directory(file)),
        ("write_file", child, fs.write_file_string(child, "child")),
        ("stat", child, fs.stat(child)),
    ]
    for method, path, operation in cases:
        error = yield from operation.flip()
        assert isinstance(error.reason, BadResource), method
        assert (error.reason.method, error.reason.path_or_descriptor) == (method, path)
    assert (yield from fs.read_file_string(file)) == "content"


@testing.effect
def test_zero_fills_files_extended_by_truncate_or_writes_past_the_end(
    fs_layer: Services[FileSystem],
):
    """zero-fills files extended by truncate or writes past the end"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    yield from fs.write_file_string(path, "abc")

    yield from fs.truncate(path, 4)
    assert (yield from fs.read_file(path)) == b"abc\0"

    file = yield from fs.open(path, flag="r+")
    yield from file.truncate(5)
    assert (yield from fs.read_file(path)) == b"abc\0\0"

    yield from file.seek(6, "start")
    yield from file.write_all(bytes([42]))
    assert (yield from fs.read_file(path)) == b"abc\0\0\0*"


@testing.effect
def test_scoped_temporary_resources_honor_prefixes_and_are_removed_when_the_scope_fails(
    fs_layer: Services[FileSystem],
):
    """scoped temporary resources honor prefixes and are removed when the scope fails"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    made: dict[str, str] = {}

    @fx.fn
    def failing():
        made["directory"] = yield from fs.make_temp_directory_scoped(
            directory=root, prefix="directory-"
        )
        made["file"] = yield from fs.make_temp_file_scoped(
            directory=root, prefix="file-", suffix=".txt"
        )
        yield from fs.write_file_string(f"{made['directory']}/file.txt", "content")
        return (yield from fx.fail("boom"))

    error = yield from fx.scoped(failing()).flip()

    assert error == "boom"
    assert _posix(made["directory"]).startswith(f"{_posix(root)}/directory-")
    assert _posix(made["file"]).startswith(f"{_posix(root)}/file-")
    assert made["file"].endswith(".txt")
    assert not (yield from fs.exists(made["directory"]))
    assert not (yield from fs.exists(made["file"]))


@testing.effect
def test_stream_emits_nothing_past_the_end_and_reports_open_failures(
    fs_layer: Services[FileSystem],
):
    """stream emits nothing past the end and reports open failures"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    empty = f"{root}/empty"
    populated = f"{root}/populated"
    missing = f"{root}/missing"
    yield from fs.write_file_string(empty, "")
    yield from fs.write_file_string(populated, "content")

    assert (yield from fs.stream(empty).run_collect()) == []
    assert (yield from fs.stream(populated, offset=20).run_collect()) == []
    error = yield from fs.stream(missing).run_drain().flip()
    assert isinstance(error.reason, NotFound)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("open", missing)


@testing.effect
def test_sink_truncates_by_default_and_appends_with_the_a_flag(fs_layer: Services[FileSystem]):
    """sink truncates by default and appends with the a flag"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    yield from fs.write_file_string(path, "old content")

    yield from stream.make(b"new").run(fs.sink(path))
    assert (yield from fs.read_file_string(path)) == "new"

    yield from stream.make(b" appended").run(fs.sink(path, flag="a"))
    assert (yield from fs.read_file_string(path)) == "new appended"


@testing.effect
def test_link_and_symlink_resolve_to_the_target_file(fs_layer: Services[FileSystem]):
    """link and symlink resolve to the target file"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    target = f"{root}/target"
    hard = f"{root}/hard"
    relative = f"{root}/relative"
    absolute = f"{root}/absolute"
    loop = f"{root}/loop-a"
    yield from fs.write_file_string(target, "content")

    yield from fs.link(target, hard)
    yield from fs.write_file_string(hard, "linked")
    assert (yield from fs.read_file_string(target)) == "linked"

    yield from fs.symlink("target", relative)
    yield from fs.symlink(target, absolute)
    assert (yield from fs.read_link(relative)) == "target"
    assert (yield from fs.read_link(absolute)) == target
    assert (yield from fs.real_path(relative)) == (yield from fs.real_path(target))
    assert (yield from fs.real_path(absolute)) == (yield from fs.real_path(target))
    assert (yield from fs.read_file_string(relative)) == "linked"

    yield from fs.symlink("loop-b", loop)
    yield from fs.symlink("loop-a", f"{root}/loop-b")
    error = yield from fs.real_path(loop).flip()
    assert not isinstance(error.reason, BadArgument)
    assert (error.reason.method, error.reason.path_or_descriptor) == ("real_path", loop)


@testing.effect
def test_utimes_sets_timestamps_and_copy_with_preserve_timestamps_keeps_mtime(
    fs_layer: Services[FileSystem],
):
    """utimes sets timestamps and copy with preserveTimestamps keeps mtime"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    source = f"{root}/source"
    destination = f"{root}/destination"
    atime = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)
    mtime = datetime(2002, 3, 4, 5, 6, 7, tzinfo=UTC)
    yield from fs.write_file_string(source, "content")

    yield from fs.utimes(source, atime, mtime)
    info = yield from fs.stat(source)
    assert info.atime == atime
    assert info.mtime == mtime

    yield from fs.copy(source, destination, preserve_timestamps=True)
    assert (yield from fs.stat(destination)).mtime == mtime


@testing.effect
def test_glob_honors_exclude_patterns(fs_layer: Services[FileSystem]):
    """glob honors exclude patterns"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{root}/src")
    yield from fs.write_file_string(f"{root}/src/index.ts", "")
    yield from fs.write_file_string(f"{root}/src/index.test.ts", "")
    yield from fs.write_file_string(f"{root}/src/readme.md", "")

    matches = yield from fs.glob("**/*.ts", root=root, exclude=("**/*.test.ts",))

    assert len(matches) == 1
    assert _posix(matches[0]).endswith("src/index.ts")


@testing.effect
def test_glob_drops_paths_a_bang_pattern_excludes(fs_layer: Services[FileSystem]):
    """glob drops paths a `!` pattern excludes"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{root}/src")
    yield from fs.write_file_string(f"{root}/src/index.ts", "")
    yield from fs.write_file_string(f"{root}/src/index.test.ts", "")
    yield from fs.write_file_string(f"{root}/src/readme.md", "")

    matches = yield from fs.glob(["**/*.ts", "!**/*.test.ts"], root=root)

    assert len(matches) == 1
    assert _posix(matches[0]).endswith("src/index.ts")


@testing.effect
def test_make_temp_directory_scoped_tolerates_an_already_removed_directory(
    fs_layer: Services[FileSystem],
):
    """makeTempDirectoryScoped tolerates an already removed directory"""
    fs = yield from _fs()

    @fx.fn
    def body():
        directory = yield from fs.make_temp_directory_scoped()
        yield from fs.remove(directory, recursive=True)
        return "body succeeded"

    assert (yield from fx.scoped(body())) == "body succeeded"


@testing.effect
def test_make_temp_file_scoped_tolerates_an_already_removed_directory(
    fs_layer: Services[FileSystem],
):
    """makeTempFileScoped tolerates an already removed directory"""
    fs = yield from _fs()

    @fx.fn
    def body():
        root = yield from fs.make_temp_directory_scoped()
        file = yield from fs.make_temp_file_scoped(directory=root)
        yield from fs.remove(os.path.dirname(file), recursive=True)
        return "body succeeded"

    assert (yield from fx.scoped(body())) == "body succeeded"


@testing.effect
def test_read_directory_entries_reports_the_type_of_each_entry_itself(
    fs_layer: Services[FileSystem],
):
    """readDirectoryEntries reports the type of each entry itself"""
    fs = yield from _fs()
    directory = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{directory}/directory")
    yield from fs.write_file_string(f"{directory}/file", "")
    yield from fs.symlink(f"{directory}/directory", f"{directory}/link")
    entries = yield from fs.read_directory_entries(directory)
    assert sorted(entries, key=lambda entry: entry.name) == [
        DirectoryEntry("directory", "Directory"),
        DirectoryEntry("file", "File"),
        DirectoryEntry("link", "SymbolicLink"),
    ]


# testGlob, run against the live file system and (as NodeFileSystem.test.ts's
# "FileSystem without typed directory listings") one whose listings report every
# entry as "Unknown", so glob learns types from stat and read_link alone.


class _UntypedFileSystem(LiveFileSystem):
    def read_directory_entries(
        self, path: str
    ) -> fx.Effect[tuple[DirectoryEntry, ...], PlatformError]:
        return self.read_directory(path).map(
            lambda names: tuple(DirectoryEntry(name, "Unknown") for name in names)
        )


untyped_fs_layer = testing.layer_fixture(fx.layer.succeed(FileSystem, _UntypedFileSystem()))


@pytest.fixture(params=["typed", "untyped"])
def glob_layer(request: pytest.FixtureRequest) -> Services[FileSystem]:
    name = "fs_layer" if request.param == "typed" else "untyped_fs_layer"
    return request.getfixturevalue(name)


@fx.fn
def _glob_fixture():
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    for directory in ("src/sub", "a", "b", ".hidden", "node_modules/pkg"):
        yield from fs.make_directory(f"{root}/{directory}", recursive=True)
    for file in (
        "README.md",
        ".env",
        "src/index.ts",
        "src/sub/deep.ts",
        "src/sub/deep.js",
        "a/x.ts",
        "b/y.ts",
        ".hidden/secret.ts",
        "node_modules/pkg/index.ts",
    ):
        yield from fs.write_file_string(f"{root}/{file}", "")
    return root


class _GlobCase(NamedTuple):
    pattern: str
    expected: list[str]
    exclude: tuple[str, ...] = ()
    dot: bool = False


_GLOB_CASES = [
    _GlobCase(
        "**/*.ts",
        ["a/x.ts", "b/y.ts", "node_modules/pkg/index.ts", "src/index.ts", "src/sub/deep.ts"],
    ),
    _GlobCase(".*", [".env", ".hidden"]),
    _GlobCase("src/**", ["src", "src/index.ts", "src/sub", "src/sub/deep.js", "src/sub/deep.ts"]),
    _GlobCase("*/", ["a", "b", "node_modules", "src"]),
    _GlobCase("{a,b}/*.ts", ["a/x.ts", "b/y.ts"]),
    _GlobCase("src/index.ts", ["src/index.ts"]),
    _GlobCase("readme.*", []),
    _GlobCase("**/.", []),
    _GlobCase("src/index.ts/.", []),
    _GlobCase("src/.", ["src"]),
    _GlobCase(
        "**/*.ts",
        [".hidden/secret.ts", "a/x.ts", "b/y.ts", "src/index.ts", "src/sub/deep.ts"],
        exclude=("node_modules",),
        dot=True,
    ),
    _GlobCase("*", ["README.md", "a", "b", "node_modules"], exclude=("**/src/", "**/README.md/")),
]


@pytest.mark.parametrize(
    "case",
    _GLOB_CASES,
    ids=[f"glob {c.pattern} (exclude: {list(c.exclude)}, dot: {c.dot})" for c in _GLOB_CASES],
)
@testing.effect
def test_glob_pattern(glob_layer: Services[FileSystem], case: _GlobCase):
    """glob $pattern (exclude: $exclude, dot: $dot)"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    assert (yield from fs.glob(case.pattern, root=root, exclude=case.exclude, dot=case.dot)) == (
        case.expected
    )


@testing.effect
def test_glob_returns_absolute_paths_for_an_absolute_pattern(glob_layer: Services[FileSystem]):
    """glob returns absolute paths for an absolute pattern"""
    fs = yield from _fs()
    root = _posix((yield from _glob_fixture()))
    assert (yield from fs.glob(f"{glob.escape(root)}/src/**/*.ts")) == [
        f"{root}/src/index.ts",
        f"{root}/src/sub/deep.ts",
    ]


@testing.effect
def test_glob_resolves_dot_dot_segments_against_root(glob_layer: Services[FileSystem]):
    """glob resolves .. segments against root"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    assert (yield from fs.glob("../a/*.ts", root=f"{root}/src")) == ["../a/x.ts"]


@testing.effect
def test_glob_returns_an_empty_array_for_a_missing_root(glob_layer: Services[FileSystem]):
    """glob returns an empty array for a missing root"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    assert (yield from fs.glob("**", root=f"{root}/missing")) == []


@testing.effect
def test_glob_includes_a_dangling_symlink(glob_layer: Services[FileSystem]):
    """glob includes a dangling symlink named by a literal or wildcard"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.symlink(f"{root}/missing", f"{root}/dangling")
    assert (yield from fs.glob("dangling", root=root)) == ["dangling"]
    assert (yield from fs.glob("dang*", root=root)) == ["dangling"]


@testing.effect
def test_glob_enters_a_symlink_only_through_a_segment_that_names_it(
    glob_layer: Services[FileSystem],
):
    """(pyfect) glob enters a symlinked directory only through a pattern segment that names
    it, never through a globstar

    Effect 4.2.1's port of this also expects the string pattern ``link/`` to match nothing
    (a symlink is not a directory), which waits for 0.8.0 with the rest of Effect's PathFilter
    reading of string patterns (``tests/_effect_titles_080.py``); a pattern list already does."""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{root}/target")
    yield from fs.write_file_string(f"{root}/target/file.ts", "")
    yield from fs.write_file_string(f"{root}/target/other.ts", "")
    yield from fs.symlink(f"{root}/target", f"{root}/link")
    # a link back to the root would loop if `**` followed it
    yield from fs.symlink(root, f"{root}/target/loop")
    assert (yield from fs.glob("**", root=root)) == [
        "link",
        "target",
        "target/file.ts",
        "target/loop",
        "target/other.ts",
    ]
    assert (yield from fs.glob("link/*.ts", root=root)) == ["link/file.ts", "link/other.ts"]
    # each rule follows the link only through its own explicit segments
    assert (yield from fs.glob(["link/file.ts", "**/*.ts"], root=root)) == [
        "link/file.ts",
        "target/file.ts",
        "target/other.ts",
    ]
    # the link itself is not a directory (Effect 4.2 for every input; a string pattern keeps
    # pyfect 0.7's answer, which follows the link, until 0.8.0)
    assert (yield from fs.glob(["link/"], root=root)) == []
    assert (yield from fs.glob("link/", root=root)) == ["link"]
    # a restriction can supply `link` as a probed name, but `**` still does not follow it
    assert (yield from fs.glob(pf.restrict(["link/file.ts", "**/*.ts"], "link/*"), root=root)) == [
        "link/file.ts"
    ]


def _filter(format: Literal["gitignore", "dockerignore"], source: str) -> pf.PathFilter:
    if format == "gitignore":
        return ignore_file.gitignore(source)
    parsed = ignore_file.dockerignore(source)
    assert isinstance(parsed, Ok)
    return parsed.value


class _FilterCase(NamedTuple):
    pattern: str
    expected: list[str]
    exclude: tuple[str, ...] | None = None
    dot: bool | None = None
    filter: tuple[Literal["gitignore", "dockerignore"], str] | None = None


_FILTER_CASES = [
    *(_FilterCase(c.pattern, c.expected, c.exclude or None, c.dot or None) for c in _GLOB_CASES),
    # the root is never a result; use `exists` to check it
    _FilterCase(".", []),
    # `filter` expectations: BuildKit's walk (tonistiigi/fsutil@ca65610) and
    # `git check-ignore --no-index`
    _FilterCase(
        "**/*.ts",
        ["a/x.ts", "b/y.ts", "node_modules/pkg/index.ts", "src/index.ts", "src/sub/deep.ts"],
        dot=True,
        filter=("dockerignore", "node_modules\n.hidden\n!node_modules/pkg/index.ts\n"),
    ),
    _FilterCase(
        "**/*.ts",
        [".hidden/secret.ts", "a/x.ts", "b/y.ts", "node_modules/pkg/index.ts", "src/index.ts"],
        dot=True,
        filter=("dockerignore", "node_modules\nsrc\n!**/index.ts\n"),
    ),
    _FilterCase(
        "**/*.ts",
        [".hidden/secret.ts", "a/x.ts", "b/y.ts", "node_modules/pkg/index.ts", "src/index.ts"],
        dot=True,
        filter=("dockerignore", "src\n!src/index.ts\nsrc\n"),
    ),
    _FilterCase(
        "**/*.ts",
        [".hidden/secret.ts", "a/x.ts", "b/y.ts", "src/index.ts", "src/sub/deep.ts"],
        dot=True,
        filter=("gitignore", "node_modules\n!node_modules/pkg/index.ts\n"),
    ),
    _FilterCase(
        "**/*.ts",
        ["b/y.ts", "src/index.ts", "src/sub/deep.ts"],
        exclude=("node_modules",),
        filter=("gitignore", "a\n!.hidden/secret.ts\n!node_modules/pkg/index.ts\n"),
    ),
    _FilterCase("*", [".env", "README.md", "src"], dot=True, filter=("gitignore", "/*/\n!/src/\n")),
    # the later exclusion outranks the inclusion
    _FilterCase(
        "*",
        ["README.md", "a", "b", "node_modules"],
        exclude=("**/src/", "**/README.md/"),
        filter=("gitignore", "!src\n"),
    ),
    # the exception is not a plain prefix of `node_modules/pkg`, so it must be read. fsutil
    # strips both trailing globs here and drops the file.
    _FilterCase(
        "node_modules/**",
        ["node_modules/pkg/index.ts"],
        dot=True,
        filter=("dockerignore", "node_modules\n!node_modules/*/**\n"),
    ),
]


@pytest.mark.parametrize(
    "case",
    _FILTER_CASES,
    ids=[
        f"glob {c.pattern} (exclude: {c.exclude}, dot: {c.dot}, filter: {c.filter})"
        for c in _FILTER_CASES
    ],
)
@testing.effect
def test_glob_filter_pattern(glob_layer: Services[FileSystem], case: _FilterCase):
    """glob $pattern (exclude: $exclude, dot: $dot, filter: $filter)

    Effect passes a plain pattern string, which pyfect reads as 0.7's string pattern until
    0.8.0; here it goes through ``path_filter.from_input``, as Effect's ``glob`` does."""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    # `exclude` patterns become `path_filter.exclude` rules after the parsed ones
    parsed = _filter(*case.filter) if case.filter else None
    excluded = pf.make(pf.exclude(pattern) for pattern in case.exclude) if case.exclude else None
    combined = pf.concat(parsed, excluded) if parsed and excluded else parsed or excluded
    selection = (
        pf.from_input(case.pattern) if case.dot is None else pf.select(case.pattern, dot=case.dot)
    )
    input = pf.restrict(selection, combined) if combined else selection
    assert (yield from fs.glob(input, root=root)) == case.expected


@testing.effect
def test_glob_applies_dot_per_rule_and_lists_every_path_for_an_empty_filter(
    glob_layer: Services[FileSystem],
):
    """glob applies dot per rule and lists every path for an empty filter"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    # rules match dot names unless told otherwise; strings do not
    assert (yield from fs.glob(pf.select([pf.include("**/*.ts")]), root=root)) == [
        ".hidden/secret.ts",
        "a/x.ts",
        "b/y.ts",
        "node_modules/pkg/index.ts",
        "src/index.ts",
        "src/sub/deep.ts",
    ]
    assert (yield from fs.glob(pf.empty, root=root)) == [
        ".env",
        ".hidden",
        ".hidden/secret.ts",
        "README.md",
        "a",
        "a/x.ts",
        "b",
        "b/y.ts",
        "node_modules",
        "node_modules/pkg",
        "node_modules/pkg/index.ts",
        "src",
        "src/index.ts",
        "src/sub",
        "src/sub/deep.js",
        "src/sub/deep.ts",
    ]


@testing.effect
def test_glob_restricts_a_selection_without_the_restriction_adding_paths(
    glob_layer: Services[FileSystem],
):
    """glob restricts a selection without the restriction adding paths"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    # the selection does not bypass the `node_modules` barrier
    ignored = ignore_file.gitignore("node_modules\n")
    assert (yield from fs.glob(pf.restrict("**/*.ts", ignored), root=root)) == [
        "a/x.ts",
        "b/y.ts",
        "src/index.ts",
        "src/sub/deep.ts",
    ]
    # a probed literal still has its ancestors evaluated
    assert (yield from fs.glob(pf.restrict("src/*.ts", [pf.exclude("src")]), root=root)) == []


@testing.effect
def test_glob_converts_an_iterable_input_once_per_call(glob_layer: Services[FileSystem]):
    """glob converts an iterable input once per call"""
    fs = yield from _fs()
    root = yield from _glob_fixture()

    def patterns_once() -> Generator[str]:
        yield "src/index.ts"

    # running the effect again does not consume a one-shot iterable again
    walk = fs.glob(patterns_once(), root=root)
    assert (yield from walk) == ["src/index.ts"]
    assert (yield from walk) == ["src/index.ts"]
    # a later call sees a changed iterable
    patterns = {"src/index.ts"}
    assert (yield from fs.glob(patterns, root=root)) == ["src/index.ts"]
    patterns.discard("src/index.ts")
    patterns.add("a/x.ts")
    assert (yield from fs.glob(patterns, root=root)) == ["a/x.ts"]


@testing.effect
def test_glob_returns_absolute_paths_for_an_absolute_pattern_whatever_the_root(
    glob_layer: Services[FileSystem],
):
    """glob returns absolute paths for an absolute pattern, whatever the root"""
    fs = yield from _fs()
    root = _posix((yield from _glob_fixture()))
    pattern = f"{glob.escape(root)}/src/**"
    expected = [
        f"{root}/src",
        f"{root}/src/index.ts",
        f"{root}/src/sub",
        f"{root}/src/sub/deep.js",
        f"{root}/src/sub/deep.ts",
    ]
    assert (yield from fs.glob(pattern)) == expected
    assert (yield from fs.glob(pattern, root=f"{root}/a")) == expected
    # the part after the literal prefix keeps its positive, relative meaning
    yield from fs.make_directory(f"{root}/!src")
    yield from fs.write_file_string(f"{root}/!src/wanted.ts", "")
    assert (yield from fs.glob(f"{glob.escape(root)}/!src/*.ts")) == [f"{root}/!src/wanted.ts"]
    # Windows cannot create a directory named `C:`
    if sys.platform != "win32":
        yield from fs.make_directory(f"{root}/C:")
        yield from fs.write_file_string(f"{root}/C:/file.ts", "")
        assert (yield from fs.glob(f"{glob.escape(root)}/C:/*")) == [f"{root}/C:/file.ts"]


@testing.effect
def test_glob_returns_paths_relative_to_an_absolute_root_without_the_root_itself(
    glob_layer: Services[FileSystem],
):
    """glob returns paths relative to an absolute root, without the root itself"""
    fs = yield from _fs()
    root = _posix((yield from _glob_fixture()))
    assert (yield from fs.glob("**/*.ts", root=f"{root}/src")) == ["index.ts", "sub/deep.ts"]
    assert (yield from fs.glob("**", root=f"{root}/src")) == [
        "index.ts",
        "sub",
        "sub/deep.js",
        "sub/deep.ts",
    ]
    # and for a filter
    assert (yield from fs.glob(pf.empty, root=f"{root}/src/sub")) == ["deep.js", "deep.ts"]


@testing.effect
def test_glob_resolves_dot_dot_segments_in_root(glob_layer: Services[FileSystem]):
    """glob resolves .. segments in root"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    assert (yield from fs.glob("*.ts", root=f"{root}/src/../a")) == ["x.ts"]
    assert (yield from fs.glob(["*.ts"], root=f"{root}/src/../a")) == ["x.ts"]


@testing.effect
def test_glob_filter_evaluates_directory_rules_against_the_entrys_own_type(
    glob_layer: Services[FileSystem],
):
    """glob filter evaluates directory rules against the entry's own type"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    yield from fs.make_directory(f"{root}/target")
    yield from fs.write_file_string(f"{root}/target/file.ts", "")
    yield from fs.symlink(f"{root}/target", f"{root}/link")
    filter = ignore_file.gitignore("link/\ntarget/\n")
    assert (yield from fs.glob(pf.restrict("**", filter), root=root)) == ["link"]
    pattern = pf.make([pf.exclude("link/")])
    assert (yield from fs.glob(pf.restrict("**", pattern), root=root)) == [
        "link",
        "target",
        "target/file.ts",
    ]
    # literal segments are probed with `stat`, which follows the link
    assert (yield from fs.glob(pf.restrict("link", filter), root=root)) == ["link"]
    assert (yield from fs.glob(pf.restrict("link/file.ts", filter), root=root)) == ["link/file.ts"]


@testing.effect
def test_glob_filter_dies_on_a_unc_path_a_dot_dot_segment_or_an_escaped_separator(
    glob_layer: Services[FileSystem],
):
    """A pattern list with a UNC path, a ``..`` segment or an escaped separator dies.
    Effect 4.2 makes such a string pattern die too; a string keeps pyfect 0.7's meaning
    until 0.8.0 (``tests/_effect_titles_080.py``)."""
    fs = yield from _fs()
    root = _posix((yield from _glob_fixture()))
    for pattern in (
        "//server/share",
        "../a/*.ts",
        "src/../a/*.ts",
        "src\\/index.ts",
        # an absolute pattern in a list, here with an escaped separator in its literal prefix
        f"{glob.escape(root)}/a\\/b/file.ts",
        # compiling discards a branch with `.` after `**`, which must not hide it
        "{**/src\\/index.ts/.,README.md}",
    ):
        exit = yield from fs.glob([pattern], root=root).exit()
        assert exit.has_dies, pattern
    # a list item that is no pattern or rule dies too
    exit = yield from fs.glob(cast("list[str]", [1]), root=root).exit()
    assert exit.has_dies
    with pytest.raises(TypeError, match="exclude and dot"):
        fs.glob(pf.empty, exclude=("x",))  # pyright: ignore[reportArgumentType]


@testing.effect
def test_glob_filter_reaches_inclusions_below_inherited_exclusions(
    glob_layer: Services[FileSystem],
):
    """glob filter reaches inclusions below inherited exclusions, with or without hints"""
    fs = yield from _fs()
    root = yield from _glob_fixture()
    target = "node_modules/pkg/index.ts"
    # every top-level entry is excluded; only node_modules can hold the inclusion
    for hint in (False, True):
        filter = pf.make(
            [
                pf.exclude(
                    PathMatcher(
                        lambda path, _directory: "/" not in path,
                        (lambda directory: directory == "") if hint else None,
                    ),
                    subtree="inherit",
                ),
                pf.include(
                    PathMatcher(
                        lambda path, _directory: path == target,
                        (lambda directory: directory == "" or target.startswith(f"{directory}/"))
                        if hint
                        else None,
                    )
                ),
            ]
        )
        assert (yield from fs.glob(pf.restrict("**/*.ts", filter), root=root)) == [target]
    scoped = pf.make(
        [pf.exclude("*", subtree="inherit"), pf.include("index.ts", scope="node_modules/pkg")]
    )
    assert (yield from fs.glob(pf.restrict("**/*.ts", scoped), root=root)) == [target]


# --- NodeFileSystem.test.ts -------------------------------------------------------------

_READY = ".watch-ready"


def _start_watch(
    fs: FileSystemService, root: str, watch: fx.Stream[WatchEvent, PlatformError]
) -> fx.Effect[fx.Fiber[WatchEvent, Any], Any]:
    """Run ``watch`` until its first event after the watcher is seen to be
    live (it reports a marker file written every 10ms)."""

    @fx.fn
    def start():
        ready = yield from fx.Deferred[None].make()
        fiber = yield from (
            watch.tap(lambda event: ready.succeed(None) if event.path == _READY else fx.void)
            .drop_until(lambda event: event.path == _READY)
            .filter(lambda event: event.path != _READY)
            .run_head()
            .flat_map(fx.from_option)
            .fork()
        )
        signal = yield from testing.with_live(
            fx.sleep("10 millis").and_then(fs.write_file_string(f"{root}/{_READY}", "")).forever()
        ).fork()
        yield from ready.wait().race_first(fiber.join().as_(None)).ensuring(signal.interrupt())
        return fiber

    return start()


@testing.effect
def test_real_path_resolves_a_directory_alias_to_its_physical_target(
    fs_layer: Services[FileSystem],
):
    """realPath resolves a directory alias to its physical target"""
    fs = yield from _fs()
    root = yield from fs.real_path((yield from fs.make_temp_directory_scoped()))
    target = os.path.join(root, "target")
    alias = os.path.join(root, "alias")
    yield from fs.make_directory(target)
    os.symlink(target, alias, target_is_directory=True)
    assert (yield from fs.real_path(alias)) == target


@testing.effect
def test_write_all_accepts_an_empty_buffer(fs_layer: Services[FileSystem]):
    """writeAll accepts an empty buffer"""
    fs = yield from _fs()
    path = yield from fs.make_temp_file_scoped()
    file = yield from fs.open(path, flag="r+")
    yield from file.write_all(b"")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no FIFOs")
@testing.effect
def test_file_handles_and_stream_read_and_write_a_fifo_sequentially(
    fs_layer: Services[FileSystem], tmp_path: Path
):
    """File handles and stream read and write a FIFO sequentially"""
    fs = yield from _fs()
    with open_fifo(str(tmp_path / "fifo")) as fifo:
        # The first bytes show that the stream has opened the FIFO, so only its writer
        # is left to keep it from ending.
        reading = fs.stream(fifo.path).tap(lambda _: fx.sync(fifo.end_writes))
        text, _ = yield from fx.all(
            reading.decode_text().run_string(),
            fx.scoped(
                fs.open(fifo.path, flag="w").flat_map(lambda file: file.write_all(b"piped text"))
            ),
            concurrency=2,
        )
    assert text == "piped text"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no pwrite")
@testing.effect
def test_write_all_does_not_rewrite_bytes_when_a_later_chunk_fails_with_espipe(
    fs_layer: Services[FileSystem], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """writeAll does not rewrite bytes when a later chunk fails with ESPIPE"""
    espipe = OSError(errno.ESPIPE, os.strerror(errno.ESPIPE))
    chunks: list[bytes] = []

    def answer(result: int | OSError) -> Callable[..., int]:
        def give(_real: object, _fd: int, data: bytes, *_position: int) -> int:
            chunks.append(bytes(data))
            if isinstance(result, OSError):
                raise result
            return result

        return give

    calls = OsCalls(monkeypatch)
    path = tmp_path / "precision.bin"
    path.write_bytes(b"")
    fs = yield from _fs()
    file = yield from fs.open(str(path), flag="r+")
    calls.watch(file)
    calls.next("pwrite", answer(1))
    calls.next("pwrite", answer(espipe))
    calls.next("write", answer(espipe))

    error = yield from file.write_all(bytes([1, 2, 3])).flip()

    assert error.cause is espipe
    assert calls.made == [("pwrite", 0), ("pwrite", 1), ("write", None)]
    assert chunks == [bytes([1, 2, 3]), bytes([2, 3]), bytes([2, 3])]


@testing.effect
def test_watch_reports_create_for_a_new_file_outside_the_current_directory(
    fs_layer: Services[FileSystem],
):
    """watch reports Create for a new file outside the current directory"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    name = "created.txt"
    path = f"{root}/{name}"
    assert not (yield from fs.exists(name))

    fiber = yield from _start_watch(fs, root, fs.watch(root))
    yield from fs.write_file_string(path, "")

    event = yield from fiber.join()
    assert (yield from fs.exists(path))
    assert event == Create(name)


@testing.effect
def test_watch_does_not_report_nested_changes_when_recursive_is_false(
    fs_layer: Services[FileSystem],
):
    """watch does not report nested changes when recursive is false"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    nested = f"{root}/nested"
    yield from fs.make_directory(nested)

    fiber = yield from _start_watch(fs, root, fs.watch(root, recursive=False))
    yield from fs.write_file_string(f"{nested}/nested.txt", "")
    yield from fs.write_file_string(f"{root}/direct.txt", "")

    assert (yield from fiber.join()).path == "direct.txt"


@testing.effect
def test_watch_is_non_recursive_when_options_are_omitted(fs_layer: Services[FileSystem]):
    """watch is non-recursive when options are omitted"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    nested = f"{root}/nested"
    yield from fs.make_directory(nested)

    fiber = yield from _start_watch(fs, root, fs.watch(root))
    yield from fs.write_file_string(f"{nested}/nested.txt", "")
    yield from fs.write_file_string(f"{root}/direct.txt", "")

    assert (yield from fiber.join()).path == "direct.txt"


class _Backend:
    def __init__(self, event: WatchEvent) -> None:
        self.event = event

    def register(
        self, path: str, info: FileInfo, *, recursive: bool, on_ready: object
    ) -> fx.Stream[WatchEvent, PlatformError]:
        return stream.make(self.event)


@testing.effect
def test_watch_uses_a_watch_backend_provided_after_the_layer_is_built(
    fs_layer: Services[FileSystem],
):
    """watch uses a WatchBackend provided after the layer is built"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    backend_event = Create("from-backend")
    event = yield from testing.with_live(
        fs.watch(root)
        .run_head()
        .pipe(fx.provide_service(WatchBackend, _Backend(backend_event)))
        .timeout("1 second")
    )
    assert event == fx.Some(backend_event)


def test_watch_prefers_the_caller_watch_backend_over_the_construction_backend(tmp_path: Path):
    """watch prefers the caller WatchBackend over the construction backend"""
    caller_event = Create("from-caller")

    @fx.fn
    def program() -> Generator[fx.Effect[Any, Any, Any], Any, Any]:
        fs = yield from _fs()
        return (
            yield from fs.watch(str(tmp_path))
            .run_head()
            .pipe(fx.provide_service(WatchBackend, _Backend(caller_event)))
        )

    construction = _Backend(Create("from-construction"))
    event = fx.run_blocking(
        program()
        .pipe(fx.provide(file_system.layer))
        .pipe(fx.provide_service(WatchBackend, construction))
    )
    assert event == fx.Some(caller_event)


@testing.effect
def test_watch_reports_nested_changes_when_recursive_is_true(fs_layer: Services[FileSystem]):
    """watch reports nested changes when recursive is true"""
    fs = yield from _fs()
    root = yield from fs.make_temp_directory_scoped()
    nested = f"{root}/nested"
    yield from fs.make_directory(nested)

    fiber = yield from _start_watch(fs, root, fs.watch(root, recursive=True))
    yield from fs.write_file_string(f"{nested}/nested.txt", "")

    assert (yield from fiber.join()).path.endswith("nested.txt")
