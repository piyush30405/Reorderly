"""Client IP: a forged X-Forwarded-For never reaches the login limiter (spec 9.1, 12).

These tests start a real Uvicorn process, because proxy-header handling is Uvicorn's, not
the application's.
"""

import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
from sqlalchemy import Engine
from sqlalchemy.engine import URL

from app.core.migrations import BACKEND_ROOT
from tests.auth_support import attempt_rows
from tests.conftest import TEST_JWT_SECRET

FORGED_IP = "6.6.6.6"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def _uvicorn(database_url: URL, *flags: str) -> Iterator[str]:
    port = _free_port()
    env = {
        **os.environ,
        "ENVIRONMENT": "test",
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "POSTGRES_DB": database_url.database or "",
        # Uvicorn's widest trust setting: --no-proxy-headers must still ignore the header.
        "FORWARDED_ALLOW_IPS": "*",
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
            *flags,
        ],
        cwd=BACKEND_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                if httpx.get(f"{base}/api/v1/health", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline or process.poll() is not None:
                raise AssertionError("uvicorn did not start")
            time.sleep(0.1)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=10)


def _failed_login_with_forged_header(base: str) -> None:
    response = httpx.post(
        f"{base}/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "whatever-password"},
        headers={"X-Forwarded-For": FORGED_IP},
        timeout=10,
    )
    assert response.status_code == 401


def test_no_proxy_headers_records_the_real_peer(
    test_database_url: URL, data_engine: Engine
) -> None:
    with _uvicorn(test_database_url, "--no-proxy-headers") as base:
        _failed_login_with_forged_header(base)

    assert [row["ip"] for row in attempt_rows(data_engine)] == ["127.0.0.1"]


def test_without_the_flag_the_forged_header_would_be_trusted(
    test_database_url: URL, data_engine: Engine
) -> None:
    # Shows the test above can fail: Uvicorn's defaults trust the header from loopback.
    with _uvicorn(test_database_url) as base:
        _failed_login_with_forged_header(base)

    assert [row["ip"] for row in attempt_rows(data_engine)] == [FORGED_IP]


def test_every_backend_start_command_disables_proxy_headers() -> None:
    commands = [
        line
        for path in (BACKEND_ROOT / "scripts" / "dev-start.sh", BACKEND_ROOT / "Dockerfile")
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"uvicorn.+app\.main:app", line) and not line.lstrip().startswith("#")
    ]

    assert len(commands) == 3  # dev-start.sh, and the Dockerfile's dev and runtime stages
    for command in commands:
        assert "--no-proxy-headers" in command, command
