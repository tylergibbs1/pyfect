"""The GitHub workflows keep the supply-chain rules of docs/security-review-2026-11.md.

Every third-party action is pinned to a full commit SHA (a tag can be moved to other code),
no workflow runs on `pull_request_target` (it hands a fork's code the base repository's
secrets), every workflow starts read-only, only the publishing job may mint an OIDC token, and
no `run:` script interpolates text a pull request author controls. Every job installs the same
uv, by its exact version and SHA-256.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from pyfect.encoding import yaml

GITHUB = Path(__file__).resolve().parent.parent / ".github"
WORKFLOWS = sorted((GITHUB / "workflows").glob("*.yml"))
# Composite actions the workflows use (`uses: ./.github/actions/...`): their steps run in the
# workflow's job, so they keep the same rules.
ACTIONS = sorted((GITHUB / "actions").glob("*/action.yml"))

# Text an outside contributor chooses: interpolated into a shell script it runs as code.
_ATTACKER_CONTEXTS = re.compile(
    r"\$\{\{\s*(github\.event\.(pull_request|issue|comment|review|head_commit|commits|pages)"
    r"|github\.head_ref)"
)


def test_there_are_workflows():
    assert {path.name for path in WORKFLOWS} >= {"ci.yml", "release.yml", "audit.yml"}
    assert {path.parent.name for path in ACTIONS} >= {"check-setup"}


def test_every_action_is_pinned_to_a_commit():
    for path in [*WORKFLOWS, *ACTIONS]:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(?:-\s+)?uses:\s*(\S+)", line)
            if match is None or match.group(1).startswith("./"):
                continue
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", match.group(1)), (
                f"{path.name}: {line.strip()} is not pinned to a commit SHA"
            )


def test_no_workflow_runs_on_pull_request_target():
    for path in WORKFLOWS:
        assert "pull_request_target" not in path.read_text(encoding="utf-8"), path.name


def test_every_workflow_starts_read_only():
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert re.search(r"(?m)^permissions:\n  contents: read\n(?!  )", text), (
            f"{path.name} must declare top-level `permissions: contents: read` and nothing more"
        )


def test_only_the_publish_job_mints_an_oidc_token():
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        count = text.count("id-token: write")
        if path.name == "release.yml":
            publish = text.split("\n  publish:\n", 1)
            assert count == 1 and len(publish) == 2 and "id-token: write" in publish[1]
        else:
            assert count == 0, f"{path.name} asks for an OIDC token"


def test_no_script_interpolates_pull_request_text():
    for path in [*WORKFLOWS, *ACTIONS]:
        text = path.read_text(encoding="utf-8")
        found = _ATTACKER_CONTEXTS.search(text)
        assert found is None, f"{path.name} interpolates {found.group(0)}...; pass it via env"


# A called workflow's token can only keep or lower its caller's permissions, never raise them,
# so a reusable workflow whose job asks for more than its caller grants never starts
# (`startup_failure`, no jobs, no logs). 0.6.13's release did that: ci.yml's check job asked for
# `actions: read` and release.yml granted only `contents: read`.
_LEVELS = {"none": 0, "read": 1, "write": 2}
_NAMES = {level: name for name, level in _LEVELS.items()}


def _mapping(value: object, where: str) -> dict[str, object]:
    assert isinstance(value, dict), f"{where} is not a mapping"
    return {str(key): item for key, item in cast("dict[object, object]", value).items()}


def _permissions(value: object, where: str) -> dict[str, int]:
    """A `permissions:` mapping as scope -> level; a scope it leaves out is `none`."""
    return {scope: _LEVELS[str(level)] for scope, level in _mapping(value, where).items()}


def _asks_for_more(granted: dict[str, int], called: Mapping[str, object], name: str) -> list[str]:
    """Each scope a job of the called workflow asks for at a higher level than the caller grants."""
    top = called.get("permissions", {})
    found: list[str] = []
    for job_id, job in _mapping(called.get("jobs"), f"{name} jobs").items():
        asked = _permissions(_mapping(job, job_id).get("permissions", top), f"{name} {job_id}")
        found += [
            f"{name} job {job_id} asks for {scope}: {_NAMES[level]}"
            for scope, level in sorted(asked.items())
            if level > granted.get(scope, 0)
        ]
    return found


def _read(path: Path) -> object:
    return yaml.parse(path.read_text(encoding="utf-8")).get_or_raise()


def _workflow(name: str) -> dict[str, object]:
    return _mapping(_read(GITHUB / "workflows" / name), name)


def test_every_reusable_workflow_call_grants_what_the_called_workflow_asks_for():
    calls = 0
    for path in WORKFLOWS:
        caller = _workflow(path.name)
        for job_id, job in _mapping(caller.get("jobs"), f"{path.name} jobs").items():
            uses = _mapping(job, job_id).get("uses")
            if not (isinstance(uses, str) and uses.startswith("./.github/workflows/")):
                continue
            calls += 1
            where = f"{path.name} job {job_id}"
            assert "permissions" in caller or "permissions" in _mapping(job, job_id), where
            granted = _permissions(
                _mapping(job, job_id).get("permissions", caller["permissions"]), where
            )
            called = uses.removeprefix("./.github/workflows/")
            assert _asks_for_more(granted, _workflow(called), called) == [], (
                f"{where} calls {called} without granting what it asks for; give the job a "
                "`permissions:` block covering it"
            )
    assert calls >= 3, "release.yml calls ci.yml, extras.yml and docs.yml"


def test_the_permission_check_rejects_a_call_that_grants_too_little():
    called = {
        "permissions": {"contents": "read"},
        "jobs": {"test": {}, "check": {"permissions": {"contents": "read", "actions": "read"}}},
    }
    assert _asks_for_more({"contents": 1}, called, "ci.yml") == [
        "ci.yml job check asks for actions: read"
    ]
    assert _asks_for_more({"contents": 1, "actions": 1}, called, "ci.yml") == []
    assert _asks_for_more({"contents": 1, "actions": 2}, called, "ci.yml") == []


# Every job installs one uv: the pinned version, checked against its SHA-256. On Linux a script
# downloads it into the runner's tool cache, where setup-uv finds it: two timed downloads at
# most, so one that stalls can't use up the job. setup-uv has the version and hash too, so
# it checks what it downloads if the cache lacks it. The shared action is the only way to do
# this but for two jobs: `publish` never checks out the repository, so it holds a copy of the
# script, and the script doesn't run on Windows.
SETUP_UV = "./.github/actions/setup-uv"
INSTALL = GITHUB / "actions" / "setup-uv" / "install.sh"
_SHARED = "actions/setup-uv"
_PUBLISH = "release.yml publish"
_WINDOWS = "ci.yml windows"
_RUN_SHARED = 'bash "$GITHUB_ACTION_PATH/install.sh"'

type Step = dict[str, object]


@dataclass(frozen=True)
class _Steps:
    """The steps of a workflow's job, or of a composite action (`job` is then empty)."""

    where: str
    job: Mapping[str, object]
    steps: list[Step]

    def uses(self, index: int) -> str:
        return str(self.steps[index].get("uses", ""))


def _steps(value: object, where: str) -> list[Step]:
    assert isinstance(value, list), f"{where} has no list of steps"
    return [_mapping(step, where) for step in cast("list[object]", value)]


def _all_steps(files: Mapping[str, object]) -> list[_Steps]:
    """The steps in parsed workflows (`ci.yml`) and actions (`actions/setup-uv`)."""
    found: list[_Steps] = []
    for name, parsed in files.items():
        top = _mapping(parsed, name)
        if name.startswith("actions/"):
            found.append(_Steps(name, {}, _steps(_mapping(top["runs"], name)["steps"], name)))
            continue
        for job_id, value in _mapping(top["jobs"], name).items():
            job, where = _mapping(value, job_id), f"{name} {job_id}"
            if "steps" in job:
                found.append(_Steps(where, job, _steps(job["steps"], where)))
    return found


def _is_setup_uv(uses: str) -> bool:
    return uses.lower().split("@")[0] == "astral-sh/setup-uv"


def _with(step: Step) -> dict[str, object]:
    return _mapping(step.get("with") or {}, "with")


def _assigned(script: str, name: str) -> str:
    """The one literal `name=value` in the script, or "": nothing outside it can set the value."""
    values = re.findall(rf"(?m)^\s*(?:export\s+|readonly\s+)?{name}=(.*)$", script)
    literal = len(values) == 1 and re.fullmatch(r"[0-9A-Za-z.]+", values[0])
    return values[0] if literal else ""


def _needing_checkout(places: list[_Steps]) -> set[str]:
    """The shared action and each local action that uses it, directly or through another."""
    needing = {SETUP_UV}
    while (
        more := {
            f"./.github/{place.where}"
            for place in places
            if place.where.startswith("actions/")
            and any(place.uses(i).rstrip("/") in needing for i in range(len(place.steps)))
        }
        - needing
    ):
        needing |= more
    return needing


def _direct_problems(place: _Steps, index: int, script: str) -> list[str]:
    """What is wrong with a step that uses astral-sh/setup-uv itself."""
    step, at = place.steps[index], f"{place.where} step {index + 1}"
    if place.where not in {_SHARED, _PUBLISH, _WINDOWS}:
        return [f"{at} uses astral-sh/setup-uv itself; use {SETUP_UV}"]
    given, found = _with(step), list[str]()
    version = str(given.get("version", ""))
    if re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        found.append(f"{at} names no exact uv version")
    elif version != _assigned(script, "version"):
        found.append(f"{at} installs another version than install.sh")
    checksum, linux = str(given.get("checksum", "")), _assigned(script, "sha256")
    if re.fullmatch(r"[0-9a-f]{64}", checksum) is None:
        found.append(f"{at} has no SHA-256")
    elif place.where != _WINDOWS and checksum != linux:
        found.append(f"{at} has another SHA-256 than install.sh")
    if extra := sorted(given.keys() - {"version", "checksum", "enable-cache"}):
        found.append(f"{at} sets {', '.join(extra)}")
    if place.where == _WINDOWS:
        if place.job.get("runs-on") != "windows-latest":
            found.append(f"{at} may use astral-sh/setup-uv itself only on windows-latest")
        return found
    before = place.steps[index - 1] if index else {}
    expected = _RUN_SHARED if place.where == _SHARED else script
    if not expected or before.get("run") != expected:
        found.append(f"{at} doesn't come right after install.sh, unchanged")
    elif before.get("shell") != "bash" or before.keys() - {"name", "run", "shell"}:
        found.append(f"{at} comes after an install.sh step with more than a name, run and bash")
    return found


_INSTALLERS = r"(?:pip[\d.]*|pipx|brew|conda|mamba|cargo|snap|apt|apt-get|npm|winget|scoop|choco)"
_OTHER_INSTALL = re.compile(
    # `pip install uv`, `pip install -U "uv==1"`, `pipx run uv`, `uv tool install uv`, on one line
    rf"\b(?:{_INSTALLERS}|uv[ \t]+tool)[ \t][^\n;|&]*?\b(?:install|run|inject|upgrade)[ \t]"
    r"(?:[^\n;|&]*[ \t])?[\"']?uv(?=$|[\s\"';|&=<>~!@\[])"
    r"|\buvx[ \t]+(?:--?\S+[ \t]+)*[\"']?uv(?=$|[\s\"'@=])"
    r"|\buv[ \t]+(?:--?\S+[ \t]+)*self[ \t]+update\b"
    # Its installers, archives and images
    r"|astral\.sh/uv|releases\.astral\.sh|github\.com/astral-sh/uv|ghcr\.io/astral-sh/uv",
    re.MULTILINE,
)
_UV_ACTION = re.compile(r"(?:^|[/_-])uv(?:$|[/_-])", re.IGNORECASE)


def _other_installs(place: _Steps, script: str) -> list[str]:
    """Each step that gets uv some way other than the script and setup-uv."""
    found: list[str] = []
    for index, step in enumerate(place.steps):
        uses, run = place.uses(index), str(step.get("run", ""))
        copy = place.where == _PUBLISH and run == script
        texts = [uses, *map(str, _with(step).values())] + ([] if copy else [run])
        another = (
            not uses.startswith("./")
            and not _is_setup_uv(uses)
            and _UV_ACTION.search(uses.split("@")[0])
        )
        pip = _UV_ACTION.search(str(_with(step).get("pip-install", "")).split("=")[0])
        if another or pip or any(_OTHER_INSTALL.search(t.replace("\\\n", " ")) for t in texts):
            found.append(f"{place.where} step {index + 1} gets uv another way")
    if _OTHER_INSTALL.search(str(place.job.get("container", ""))):
        found.append(f"{place.where} runs in a uv image")
    return found


def _script_problems(script: str) -> list[str]:
    """What its text shows about the script's limits; test_setup_uv_script.py runs it."""
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    found: list[str] = []
    if not _assigned(script, "version") or not _assigned(script, "sha256"):
        found.append("install.sh doesn't set version and sha256 once each, to literals")
    if "${{" in script:
        found.append("install.sh has a ${{ }}, which the copy in release.yml would expand")
    calls = re.findall(r"(?m)^\s*(?:if\s+!?\s*)?download\s+https://", code)
    if len(calls) != 2 or re.search(r"\b(?:for|while|until)\b|--retry", code):
        found.append("install.sh doesn't download exactly twice at most")
    timed = re.findall(r"\btimeout --kill-after=\d+ \d+ curl ", code)
    if len(timed) != 1 or len(re.findall(r"\b(?:curl|wget)\b", code)) != 1:
        found.append("install.sh doesn't put a time limit on its one curl command")
    checked, unpacked = code.find("sha256sum -c"), code.find("tar -x")
    if not 0 <= checked < unpacked:
        found.append("install.sh doesn't check the hash before it unpacks")
    return found


def _uv_problems(files: Mapping[str, object], script: str) -> list[str]:
    """Every way the workflows and actions break the rules above (see `_unreal_hashes` too)."""
    places = _all_steps(files)
    needing = _needing_checkout(places)
    found = _script_problems(script)
    direct: set[str] = set()
    for place in places:
        checked_out = False
        for index, step in enumerate(place.steps):
            uses, at = place.uses(index), f"{place.where} step {index + 1}"
            if uses.startswith("actions/checkout@"):
                if place.where == _PUBLISH:
                    found.append(f"{at} checks out the repository")
                elsewhere = _with(step).keys() & {"path", "repository", "sparse-checkout"}
                checked_out = checked_out or ("if" not in step and not elsewhere)
            installs = _is_setup_uv(uses) or uses.rstrip("/") in needing
            if installs and ("if" in step or "continue-on-error" in step):
                found.append(f"{at} may be skipped or fail unnoticed")
            if installs and "continue-on-error" in place.job:
                found.append(f"{place.where} may fail unnoticed")
            if _is_setup_uv(uses):
                direct.add(place.where)
                found += _direct_problems(place, index, script)
            elif uses.rstrip("/") in needing and place.job and not checked_out:
                found.append(f"{at} uses {uses} before it checks out the repository")
        found += _other_installs(place, script)
    found += [f"{w} doesn't use setup-uv" for w in (_SHARED, _PUBLISH, _WINDOWS) if w not in direct]
    return found


def _real_hash(value: str) -> bool:
    """Whether `value` could be a SHA-256, not a placeholder: 64 hex digits, varied, unrepeated."""
    return (
        re.fullmatch(r"[0-9a-f]{64}", value) is not None
        and len(set(value)) >= 10
        and not any(value == value[:size] * (64 // size) for size in (16, 32))
    )


def _unreal_hashes(files: Mapping[str, object], script: str) -> list[str]:
    hashes = {"install.sh": _assigned(script, "sha256")}
    for place in _all_steps(files):
        for index in range(len(place.steps)):
            if _is_setup_uv(place.uses(index)) and place.where in {_SHARED, _PUBLISH, _WINDOWS}:
                hashes[place.where] = str(_with(place.steps[index]).get("checksum", ""))
    found = [f"{where}: {value!r}" for where, value in hashes.items() if not _real_hash(value)]
    if not found and hashes.get(_WINDOWS) == hashes["install.sh"]:
        found.append(f"{_WINDOWS} has the Linux archive's hash")
    return found


def _install_script() -> str:
    return INSTALL.read_text(encoding="utf-8") if INSTALL.exists() else ""


def _parsed() -> dict[str, object]:
    files = {path.name: _read(path) for path in WORKFLOWS}
    for path in ACTIONS:
        files[f"actions/{path.parent.name}"] = _read(path)
    return files


def test_every_job_installs_one_pinned_and_checked_uv():
    problems = _uv_problems(_parsed(), _install_script())
    assert problems == [], "\n".join(problems)


def test_every_uv_hash_is_a_real_one():
    problems = _unreal_hashes(_parsed(), _install_script())
    assert problems == [], "put the release's published SHA-256 here:\n" + "\n".join(problems)


_CHECKED_TOGETHER = ("0.13.10", "39b6ce43875c196a579e31635b11aa2a2036384a")
"""The uv version and attest-action commit that were last checked to work together."""


def _uv_and_attest(files: Mapping[str, object], script: str) -> set[tuple[str, str]]:
    return {
        (_assigned(script, "version"), place.uses(index).partition("@")[2])
        for place in _all_steps(files)
        for index in range(len(place.steps))
        if place.uses(index).lower().startswith("astral-sh/attest-action@")
    }


def test_the_uv_version_and_the_attest_action_change_together():
    """A reminder to check them again; it can't tell whether they do work together."""
    assert _uv_and_attest(_parsed(), _install_script()) == {_CHECKED_TOGETHER}, (
        "check that this uv version supports the uv settings in attest-action's pyproject.toml at "
        "this commit, then update _CHECKED_TOGETHER"
    )


# Small workflows that break one rule each.

_HASH = "0f1e2d3c4b5a69788796a5b4c3d2e1f00123456789abcdef0011223344556677"
_WINDOWS_HASH = _HASH[::-1]
_PINNED = "astral-sh/setup-uv@" + "a" * 40
_CHECKOUT: Step = {"uses": "actions/checkout@" + "b" * 40}
_SCRIPT = f"""\
version=1.2.3
sha256={_HASH}
download() {{
  timeout --kill-after=2 15 curl -o "$archive" "$1"
}}
if ! download https://one.example; then
  download https://two.example
fi
echo "$sha256  $archive" | sha256sum -c -
tar -xzf "$archive"
"""


def _setup(checksum: str = _HASH, version: str = "1.2.3") -> Step:
    return {"uses": _PINNED, "with": {"version": version, "checksum": checksum}}


def _example(
    *,
    shared: list[Step] | None = None,
    publish: list[Step] | None = None,
    windows: list[Step] | None = None,
    lint: list[Step] | None = None,
) -> dict[str, object]:
    """Workflows that keep the rules, but for the steps given."""
    run: Step = {"run": _RUN_SHARED, "shell": "bash"}
    copy: Step = {"run": _SCRIPT, "shell": "bash"}
    return {
        "actions/setup-uv": {"runs": {"steps": shared or [run, _setup()]}},
        "actions/check-setup": {"runs": {"steps": [{"uses": SETUP_UV}]}},
        "release.yml": {"jobs": {"publish": {"steps": publish or [copy, _setup()]}}},
        "ci.yml": {
            "jobs": {
                "windows": {
                    "runs-on": "windows-latest",
                    "steps": windows or [_setup(_WINDOWS_HASH)],
                },
                "lint": {"steps": lint or [_CHECKOUT, {"uses": SETUP_UV}]},
            }
        },
    }


def test_the_uv_rules_accept_workflows_that_keep_them():
    assert _uv_problems(_example(), _SCRIPT) == []
    assert _unreal_hashes(_example(), _SCRIPT) == []
    through: list[Step] = [_CHECKOUT, {"uses": "./.github/actions/check-setup"}]
    assert _uv_problems(_example(lint=through), _SCRIPT) == []


_COPY: Step = {"run": _SCRIPT, "shell": "bash"}
_SHARED_RUN: Step = {"run": _RUN_SHARED, "shell": "bash"}


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        pytest.param(
            _example(lint=[_CHECKOUT, {"uses": _PINNED}]),
            f"ci.yml lint step 2 uses astral-sh/setup-uv itself; use {SETUP_UV}",
            id="a-new-unpinned-job",
        ),
        pytest.param(
            _example(lint=[_CHECKOUT, {"uses": "Astral-sh/Setup-UV@" + "a" * 40}]),
            f"ci.yml lint step 2 uses astral-sh/setup-uv itself; use {SETUP_UV}",
            id="in-another-case",
        ),
        pytest.param(
            _example(windows=[_setup(_WINDOWS_HASH, "latest")]),
            "ci.yml windows step 1 names no exact uv version",
            id="no-exact-version",
        ),
        pytest.param(
            _example(windows=[_setup(_WINDOWS_HASH, "1.2.4")]),
            "ci.yml windows step 1 installs another version than install.sh",
            id="another-version",
        ),
        pytest.param(
            _example(windows=[_setup("")]),
            "ci.yml windows step 1 has no SHA-256",
            id="no-hash",
        ),
        pytest.param(
            _example(publish=[_COPY, _setup(_WINDOWS_HASH)]),
            "release.yml publish step 2 has another SHA-256 than install.sh",
            id="another-hash",
        ),
        pytest.param(
            _example(shared=[_SHARED_RUN, _setup() | {"continue-on-error": True}]),
            "actions/setup-uv step 2 may be skipped or fail unnoticed",
            id="continue-on-error",
        ),
        pytest.param(
            _example(publish=[_COPY | {"run": _SCRIPT.replace("15", "16")}, _setup()]),
            "release.yml publish step 2 doesn't come right after install.sh, unchanged",
            id="a-copy-one-character-off",
        ),
        pytest.param(
            _example(shared=[_SHARED_RUN, {"run": "true", "shell": "bash"}, _setup()]),
            "actions/setup-uv step 3 doesn't come right after install.sh, unchanged",
            id="a-step-in-between",
        ),
        pytest.param(
            _example(publish=[_COPY | {"continue-on-error": True}, _setup()]),
            "release.yml publish step 2 comes after an install.sh step with more than a name, "
            "run and bash",
            id="an-install-that-may-fail",
        ),
        pytest.param(
            _example(publish=[_CHECKOUT, _COPY, _setup()]),
            "release.yml publish step 1 checks out the repository",
            id="a-checkout-in-publish",
        ),
        pytest.param(
            _example(lint=[{"uses": SETUP_UV}, _CHECKOUT]),
            f"ci.yml lint step 1 uses {SETUP_UV} before it checks out the repository",
            id="no-checkout-before",
        ),
        pytest.param(
            _example(lint=[{"uses": "./.github/actions/check-setup"}]),
            "ci.yml lint step 1 uses ./.github/actions/check-setup before it checks out the "
            "repository",
            id="no-checkout-before-an-action-that-uses-it",
        ),
    ],
)
def test_the_uv_rules_reject(files: dict[str, object], problem: str):
    assert _uv_problems(files, _SCRIPT) == [problem]


@pytest.mark.parametrize(
    "step",
    [
        {"run": "pip install uv"},
        {"run": 'python -m pip install --upgrade \\\n  "uv==1.2.3"'},
        {"run": "pipx install uv"},
        {"run": "curl -LsSf https://astral.sh/uv/install.sh | sh"},
        {"run": "uv self update"},
        {"run": "uv tool install uv"},
        {"run": "uvx uv@latest --version"},
        {"run": _SCRIPT.replace("one.example", "releases.astral.sh/github/uv")},
        {"uses": "someone/install-uv@" + "a" * 40},
        {"uses": "docker://ghcr.io/astral-sh/uv:latest"},
        {"uses": "actions/setup-python@" + "a" * 40, "with": {"pip-install": "uv"}},
    ],
    ids=lambda step: str(step.get("run") or step["uses"]).split("\n")[0],
)
def test_the_uv_rules_reject_uv_installed_another_way(step: Step):
    files = _example(lint=[_CHECKOUT, step])
    assert _uv_problems(files, _SCRIPT) == ["ci.yml lint step 2 gets uv another way"]


@pytest.mark.parametrize(
    "run",
    [
        "uv sync --locked",
        "uv pip install -q --python .venv/bin/python . pytest",
        "pip install build && uv venv",
        "uv run --no-sync pytest -q",
        'uvx "$ruff" check .',
        "uv python install 3.14.10t",
        "uv pip install -e .\nuv pip list",
    ],
)
def test_the_uv_rules_accept_using_uv(run: str):
    assert _uv_problems(_example(lint=[_CHECKOUT, {"uses": SETUP_UV}, {"run": run}]), _SCRIPT) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "  download https://two",
            "  download https://two.example\n  download https://two",
            "install.sh doesn't download exactly twice at most",
        ),
        (
            "curl -o",
            "curl --retry 3 -o",
            "install.sh doesn't download exactly twice at most",
        ),
        (
            "timeout --kill-after=2 15 curl",
            "curl",
            "install.sh doesn't put a time limit on its one curl command",
        ),
        (
            'echo "$sha256  $archive" | sha256sum -c -\ntar -xzf "$archive"\n',
            'tar -xzf "$archive"\necho "$sha256  $archive" | sha256sum -c -\n',
            "install.sh doesn't check the hash before it unpacks",
        ),
        (
            f"sha256={_HASH}",
            f"sha256=${{UV_SHA256:-{_HASH}}}",
            "install.sh doesn't set version and sha256 once each, to literals",
        ),
        (
            "version=1.2.3",
            "version=1.2.3\nversion=1.2.4",
            "install.sh doesn't set version and sha256 once each, to literals",
        ),
    ],
    ids=["three-downloads", "curl-retries", "no-time-limit", "late-check", "override", "set-twice"],
)
def test_the_script_rules_reject(old: str, new: str, problem: str):
    assert old in _SCRIPT
    assert _script_problems(_SCRIPT) == []
    assert _script_problems(_SCRIPT.replace(old, new)) == [problem]


@pytest.mark.parametrize("value", ["0" * 64, "0123456789abcdef" * 4, _HASH[:63], "<sha256>", ""])
def test_the_hash_check_rejects_a_placeholder(value: str):
    assert _real_hash(_HASH)
    assert not _real_hash(value)
    script = _SCRIPT.replace(_HASH, value)
    assert _unreal_hashes(_example(), script) != []
    assert _unreal_hashes(_example(windows=[_setup(value)]), _SCRIPT) == [
        f"ci.yml windows: {value!r}"
    ]


def test_the_hash_check_rejects_one_hash_for_both_archives():
    assert _unreal_hashes(_example(windows=[_setup()]), _SCRIPT) == [
        "ci.yml windows has the Linux archive's hash"
    ]


def test_the_attest_action_check_sees_either_change():
    attest = "astral-sh/attest-action@" + "c" * 40
    files = _example(publish=[_COPY, _setup(), {"uses": attest}])
    assert _uv_and_attest(files, _SCRIPT) == {("1.2.3", "c" * 40)}
    assert _uv_and_attest(files, _SCRIPT.replace("1.2.3", "1.2.4")) == {("1.2.4", "c" * 40)}
    moved = _example(publish=[_COPY, _setup(), {"uses": "astral-sh/attest-action@" + "d" * 40}])
    assert _uv_and_attest(moved, _SCRIPT) == {("1.2.3", "d" * 40)}
