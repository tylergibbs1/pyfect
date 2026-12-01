"""``.github/actions/setup-uv/install.sh`` downloads uv at most twice, checks it, and only then
puts it in the runner's tool cache.

Each test runs a copy of the script on a ``PATH`` of its own: the real tools it uses, with a fake
``curl`` that answers from a file and a fake ``uname``, so nothing is downloaded. The copy has the
fake archive's hash in place of uv's, and a one-second time limit where a download stalls.
"""

import hashlib
import io
import re
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from _subprocess import SUBPROCESS_TIMEOUT

SCRIPT = (
    Path(__file__).resolve().parent.parent / ".github" / "actions" / "setup-uv" / "install.sh"
).read_text(encoding="utf-8")
_NAME = "uv-x86_64-unknown-linux-gnu"
_TOOLS = (
    "bash",
    "cp",
    "gzip",
    "mkdir",
    "mktemp",
    "mv",
    "rm",
    "sha256sum",
    "sleep",
    "tar",
    "timeout",
    "touch",
)
_found = re.search(r"(?m)^version=(.+)$", SCRIPT)
assert _found is not None
VERSION = _found[1]

_CURL = """\
n=1
while [ -e "{home}/call$n" ]; do n=$((n + 1)); done
printf '%s\\n' "$@" > "{home}/call$n"
while [ "$1" != -o ]; do shift; done
if [ -e "$2" ]; then touch "{home}/partial-file-left"; fi
read -r answer < "{home}/answer$n"
case "$answer" in
  archive) cp "{home}/archive" "$2" ;;
  stall) echo partial > "$2"; exec sleep 600 ;;
  *) echo partial > "$2"; exit 56 ;;
esac
"""


def _program(text: str) -> bytes:
    return f"#!{shutil.which('bash')}\n{text}\n".encode()


def _archive(says: str = f"uv {VERSION} (0123abcd 2026-11-24)", *, uvx: bool = True) -> bytes:
    """An archive laid out as uv's, its ``uv`` a script that prints ``says``."""
    files = {"uv": _program(f"echo '{says}'")} | ({"uvx": _program("true")} if uvx else {})
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(f"{_NAME}/{name}")
            member.size, member.mode = len(content), 0o755
            tar.addfile(member, io.BytesIO(content))
    return packed.getvalue()


@dataclass(frozen=True)
class _Result:
    code: int
    output: str
    calls: list[list[str]]
    """Each ``curl``'s arguments."""


class _Runner:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.bin = home / "bin"
        self.bin.mkdir()
        self.cache = home / "tools" / "uv" / VERSION
        self.entry = self.cache / "x86_64"
        self.complete = self.cache / "x86_64.complete"
        for tool in _TOOLS:
            real = shutil.which(tool)
            if real is None:
                pytest.skip(f"install.sh runs on Linux, and {tool} is missing here")
            (self.bin / tool).symlink_to(real)
        self.fake("curl", _CURL.format(home=home))

    def fake(self, name: str, text: str) -> None:
        path = self.bin / name
        path.unlink(missing_ok=True)
        path.write_bytes(_program(text))
        path.chmod(0o755)

    def cached(self) -> set[str]:
        """What the tool cache holds for this version: scratch files would show up here."""
        return {path.name for path in self.cache.iterdir()} if self.cache.exists() else set()

    def add_entry(self) -> None:
        self.entry.mkdir(parents=True)
        (self.entry / "uv").write_text("older")
        self.complete.touch()

    def run(
        self,
        *answers: str,
        archive: bytes | None = None,
        sha256: str | None = None,
        platform: str = "Linux x86_64",
    ) -> _Result:
        archive = _archive() if archive is None else archive
        (self.home / "archive").write_bytes(archive)
        for n, answer in enumerate(answers, 1):
            (self.home / f"answer{n}").write_text(f"{answer}\n")
        self.fake("uname", f"echo '{platform}'")
        changes = {r"^sha256=.*$": f"sha256={sha256 or hashlib.sha256(archive).hexdigest()}"}
        if "stall" in answers:
            changes[r"--kill-after=2 15 curl"] = "--kill-after=1 1 curl"
        script = SCRIPT
        for old, new in changes.items():
            script, count = re.subn(old, new, script, flags=re.MULTILINE)
            assert count == 1, old
        before, after = SCRIPT.splitlines(), script.splitlines()
        assert len(before) == len(after)
        assert sum(a != b for a, b in zip(before, after, strict=True)) <= len(changes)
        copy = self.home / "install.sh"
        copy.write_text(script)
        done = subprocess.run(
            [str(self.bin / "bash"), str(copy)],
            env={"PATH": str(self.bin), "RUNNER_TOOL_CACHE": str(self.home / "tools")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=SUBPROCESS_TIMEOUT,
        )
        calls = [
            path.read_text().splitlines()
            for n in (1, 2, 3)
            if (path := self.home / f"call{n}").exists()
        ]
        assert not (self.home / "partial-file-left").exists()
        return _Result(done.returncode, done.stdout, calls)


@pytest.fixture
def runner(tmp_path: Path) -> _Runner:
    return _Runner(tmp_path)


def _installed(runner: _Runner) -> bool:
    return (
        runner.cached() == {"x86_64", "x86_64.complete"}
        and {path.name for path in runner.entry.iterdir()} == {"uv", "uvx"}
        and VERSION in (runner.entry / "uv").read_text()
    )


def test_one_download_installs_uv(runner: _Runner):
    result = runner.run("archive")
    assert (result.code, len(result.calls)) == (0, 1), result.output
    assert "::warning::" not in result.output
    assert _installed(runner)
    assert result.calls[0][-1] == (
        f"https://releases.astral.sh/github/uv/releases/download/{VERSION}/{_NAME}.tar.gz"
    )


@pytest.mark.parametrize("first", ["fail", "stall"])
def test_a_second_download_follows_one_that_fails_or_stalls(runner: _Runner, first: str):
    result = runner.run(first, "archive")
    assert (result.code, len(result.calls)) == (0, 2), result.output
    assert result.output.count("::warning::uv download 1 of 2 failed") == 1
    assert _installed(runner)
    assert result.calls[1][-1] == (
        f"https://github.com/astral-sh/uv/releases/download/{VERSION}/{_NAME}.tar.gz"
    )


@pytest.mark.parametrize("answer", ["fail", "stall"])
def test_there_is_no_third_download(runner: _Runner, answer: str):
    result = runner.run(answer, answer, "archive")
    assert (result.code, len(result.calls)) == (1, 2), result.output
    assert result.output.count("::warning::") == 1
    assert "::error::uv download 2 of 2 failed" in result.output
    assert runner.cached() == set()


def test_a_wrong_hash_fails_after_one_download(runner: _Runner):
    result = runner.run("archive", "archive", sha256="a" * 64)
    assert (result.code, len(result.calls)) == (1, 1), result.output
    assert "::warning::" not in result.output
    assert "has the wrong SHA-256" in result.output
    assert runner.cached() == set()


@pytest.mark.parametrize(
    ("archive", "error"),
    [
        pytest.param(b"not an archive", "can't be unpacked", id="not-an-archive"),
        pytest.param(_archive(uvx=False), "lacks uv or uvx", id="no-uvx"),
        pytest.param(_archive("uv 0.0.1"), "not uv 0.0.1", id="another-version"),
        pytest.param(_archive(f"uv {VERSION}0"), f"not uv {VERSION}0", id="a-longer-version"),
    ],
)
def test_an_archive_that_isnt_this_uv_fails(runner: _Runner, archive: bytes, error: str):
    result = runner.run("archive", "archive", archive=archive)
    assert (result.code, len(result.calls)) == (1, 1), result.output
    assert "::warning::" not in result.output
    assert "::error::" in result.output and error in result.output
    assert runner.cached() == set()


@pytest.mark.parametrize("platform", ["Linux aarch64", "Darwin arm64"])
def test_another_platform_fails_before_any_download(runner: _Runner, platform: str):
    result = runner.run("archive", platform=platform)
    assert (result.code, result.calls) == (1, []), result.output
    assert f"::error::this installs uv on Linux x86_64, not on {platform}" in result.output
    assert runner.cached() == set()


def test_an_entry_already_there_is_replaced(runner: _Runner):
    runner.add_entry()
    result = runner.run("archive")
    assert (result.code, len(result.calls)) == (0, 1), result.output
    assert _installed(runner)


def test_an_entry_already_there_stays_if_the_new_one_fails(runner: _Runner):
    runner.add_entry()
    result = runner.run("archive", sha256="a" * 64)
    assert (result.code, len(result.calls)) == (1, 1), result.output
    assert runner.cached() == {"x86_64", "x86_64.complete"}
    assert (runner.entry / "uv").read_text() == "older"


def test_an_entry_is_never_complete_if_it_cant_be_put_in_place(runner: _Runner):
    runner.add_entry()
    real = shutil.which("mv")
    runner.fake("mv", f'case "$2" in */x86_64) exit 1 ;; esac\nexec {real} "$@"')
    result = runner.run("archive")
    assert (result.code, len(result.calls)) == (1, 1), result.output
    assert runner.cached() == set()
