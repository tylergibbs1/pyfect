"""A throwaway MySQL server for the mysql driver's tests, in Docker.

``mysql_server`` (session scope) starts one container of the official
``mysql`` image the first time a test asks for it and removes it when the
test process exits. ``mysql_autocommit_off_server`` does the same with a
second container, whose global ``autocommit`` is off from its start.
Containers carry the ``pyfect.test=mysql`` label and the pid of the
process that started them; a session first removes the labelled
containers of processes that are gone (a crashed run), so none outlive
their session for long. Without Docker (or asyncmy), the tests
that need a server skip.

The database ``test`` is empty at start; ``root`` (password ``root``) and
``test`` (password ``test``, all privileges on ``test``) can log in.
"""

from __future__ import annotations

import atexit
import json
import os
import ssl
import subprocess
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import _container_images
import pytest

from pyfect import redacted

from . import _docker as _containers
from ._shared_server import SharedServer

IMAGE = _container_images.image("mysql").local
LABEL = "pyfect.test=mysql"
_STARTUP_TIMEOUT = 180.0


@dataclass(frozen=True)
class MysqlServer:
    host: str
    port: int
    container: str

    def uri(self, root: bool = False) -> str:
        user = "root:root" if root else "test:test"
        return f"mysql://{user}@{self.host}:{self.port}/test"

    @property
    def url(self) -> redacted.Redacted[str]:
        return redacted.make(self.uri())

    @property
    def root_url(self) -> redacted.Redacted[str]:
        return redacted.make(self.uri(root=True))

    def tls_url(self, user: str, password: str) -> redacted.Redacted[str]:
        options = quote(json.dumps({"ca": self.tls_ca()}))
        return redacted.make(
            f"mysql://{quote(user)}:{quote(password)}@{self.host}:{self.port}?ssl={options}"
        )

    def tls_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=self.tls_ca())
        # The image's generated certificate does not name the host's loopback address.
        context.check_hostname = False
        return context

    def tls_ca(self) -> str:
        result = _docker("exec", self.container, "cat", "/var/lib/mysql/ca.pem")
        result.check_returncode()
        return result.stdout


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return _containers.docker(*args, timeout=timeout)


def reap_stale() -> list[str]:
    """Remove the labelled containers whose owning process is gone."""
    return _containers.reap_stale(LABEL)


def _waiting(server: MysqlServer) -> str | None:
    """``None`` once ``test`` can log in over TCP: the image's init server listens on no port,
    so a TCP login means the final server is up."""
    probe = _docker(
        "exec",
        server.container,
        "mysql",
        "--protocol=TCP",
        "-h127.0.0.1",
        "-utest",
        "-ptest",
        "-e",
        "SELECT 1",
        "test",
        timeout=30,
    )
    return None if probe.returncode == 0 else f"test cannot log in yet: {probe.stderr.strip()}"


def _wait_ready(server: MysqlServer) -> None:
    _containers.wait_ready(
        "MySQL", server.container, lambda: _waiting(server), _STARTUP_TIMEOUT, 0.5
    )


def _start() -> MysqlServer:
    return _start_with()


def _start_autocommit_off() -> MysqlServer:
    return _start_with("--autocommit=0")


def _start_with(*flags: str) -> MysqlServer:
    _containers.require_docker()
    reap_stale()
    _containers.pull(IMAGE)
    started = _docker(
        "run",
        "-d",
        "--label",
        LABEL,
        "--label",
        f"{_containers.OWNER}={os.getpid()}",
        "-p",
        "127.0.0.1::3306",
        "--tmpfs",
        "/var/lib/mysql",
        "-e",
        "MYSQL_ROOT_PASSWORD=root",
        "-e",
        "MYSQL_ROOT_HOST=%",
        "-e",
        "MYSQL_DATABASE=test",
        "-e",
        "MYSQL_USER=test",
        "-e",
        "MYSQL_PASSWORD=test",
        IMAGE,
        "--innodb-flush-log-at-trx-commit=0",
        "--skip-log-bin",
        *flags,
    )
    if started.returncode != 0:
        raise _containers.ContainerFailed(f"cannot start MySQL: {started.stderr.strip()}")
    container = started.stdout.strip()
    atexit.register(_containers.remove, container)
    try:
        server = MysqlServer("127.0.0.1", _containers.published_port(container, 3306), container)
        _wait_ready(server)
    except BaseException:
        _containers.remove(container)
        raise
    return server


SERVER = SharedServer[MysqlServer](
    "MySQL server", "asyncmy", (RuntimeError, OSError, subprocess.SubprocessError)
)

AUTOCOMMIT_OFF_SERVER = SharedServer[MysqlServer](
    "MySQL server with autocommit off",
    "asyncmy",
    (RuntimeError, OSError, subprocess.SubprocessError),
)


def server() -> MysqlServer:
    """The shared server, started on first use (``_shared_server``)."""
    return SERVER.get(_start)


@pytest.fixture(scope="session")
def mysql_server() -> MysqlServer:
    return server()


@pytest.fixture(scope="session")
def mysql_autocommit_off_server() -> MysqlServer:
    return AUTOCOMMIT_OFF_SERVER.get(_start_autocommit_off)


def query_now(
    sql: str, *, root: bool = False, on: MysqlServer | None = None
) -> list[tuple[Any, ...]]:
    """Run ``sql`` with the ``mysql`` client in the container of ``on`` (the
    shared server by default), in a session of its own; the rows come back
    as tab-separated text."""
    current = server() if on is None else on
    user, password = ("root", "root") if root else ("test", "test")
    ran = _docker(
        "exec",
        current.container,
        "mysql",
        "--protocol=TCP",
        "-h127.0.0.1",
        f"-u{user}",
        f"-p{password}",
        "-N",
        "-B",
        "-e",
        sql,
        "test",
    )
    if ran.returncode != 0:
        raise RuntimeError(ran.stderr.strip())
    return [tuple(line.split("\t")) for line in ran.stdout.splitlines()]


__all__ = [
    "IMAGE",
    "LABEL",
    "MysqlServer",
    "mysql_autocommit_off_server",
    "mysql_server",
    "query_now",
    "reap_stale",
    "server",
]
