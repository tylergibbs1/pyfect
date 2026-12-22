"""zsh for the completion tests: the installed one, else the pinned image's (CI's Linux runners
have none). With neither, the test skips, which fails in CI (``tests/_skips.py``)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import _container_images
import pytest
from _subprocess import run_program

from oracle._docker import pull, require_docker

IMAGE = _container_images.image("zsh").local


def run_zsh(script: str, directory: Path) -> str:
    """What zsh prints running ``script``, which finds ``directory`` as its ``$1``."""
    if shutil.which("zsh") is not None:
        return run_program(["zsh", "-fc", script, "zsh", str(directory)], cwd=directory)
    try:
        require_docker()
        pull(IMAGE)
    except RuntimeError as error:
        pytest.skip(f"zsh is not installed, and {error}")
    # compinit ignores a completion directory that belongs to another user.
    user = f"{os.getuid()}:{os.getgid()}"
    options = ["--rm", "--network", "none", "--user", user, "--volume", f"{directory}:/scripts:ro"]
    return run_program(
        ["docker", "run", *options, IMAGE, "zsh", "-fc", script, "zsh", "/scripts"], cwd=directory
    )
