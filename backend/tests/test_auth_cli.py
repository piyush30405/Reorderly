"""The create-owner command (docs/adr/0006 "Owner bootstrap and first login"; spec section 6).

Every test runs against the real test database and checks the rows actually stored.
"""

import io
import logging
import os
import select
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.core.migrations import BACKEND_ROOT
from app.core.security import verify_password_sync
from app.modules.auth import bootstrap, cli
from app.modules.auth.models import UserRole
from tests.auth_support import PASSWORD, _lock_waiters, audit_rows, create_user
from tests.conftest import TEST_JWT_SECRET, run_alembic, settings_for

EMAIL = "owner@example.com"
NAME = "Store Owner"
DEFAULT_ARGS = ("create-owner", "--email", EMAIL, "--name", NAME)

Prompt = Callable[[str], str]


def _no_prompt(_: str) -> str:
    raise AssertionError("the password must not be asked for")


def run(
    settings: Settings,
    *args: str,
    prompts: list[str] | Prompt | None = None,
    stdin: str = "",
) -> tuple[int, str, str]:
    """Run the command in-process; returns (exit code, stdout, stderr)."""
    if isinstance(prompts, list):
        answers = iter(prompts)

        def prompt(_: str) -> str:
            return next(answers)

    else:
        prompt = prompts or _no_prompt
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        list(args or DEFAULT_ARGS),
        settings=settings,
        stdin=io.StringIO(stdin),
        stdout=out,
        stderr=err,
        prompt=prompt,
    )
    return code, out.getvalue(), err.getvalue()


def users(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT email, full_name, role::text AS role, is_active, password_hash "
                "FROM users ORDER BY created_at, email"
            )
        )
        return [dict(row) for row in rows.mappings()]


def adds_user_on_confirmation(engine: Engine, **user: Any) -> Prompt:
    """A prompt that answers PASSWORD, and creates ``user`` just before the second answer:
    the account appears after the pre-check but before the locked insert."""

    def prompt(label: str) -> str:
        if label.startswith("Repeat"):
            create_user(engine, **user)
        return PASSWORD

    return prompt


@pytest.fixture
def settings(make_settings: Callable[..., Settings]) -> Settings:
    return make_settings()


# --- Success ------------------------------------------------------------------------------


def test_creates_the_first_owner_with_an_argon2id_hash_and_an_audit_row(
    settings: Settings, data_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        code, out, err = run(
            settings,
            *("create-owner", "--email", " Owner@Example.COM ", "--name", "  Store Owner "),
            prompts=[PASSWORD, PASSWORD],
        )

    assert (code, err) == (0, "")
    assert "Owner created for owner@example.com" in out
    [owner] = users(data_engine)
    assert (owner["email"], owner["full_name"], owner["role"], owner["is_active"]) == (
        EMAIL,
        NAME,
        "OWNER",
        True,
    )
    assert owner["password_hash"].startswith("$argon2id$")
    assert PASSWORD not in owner["password_hash"]
    assert verify_password_sync(owner["password_hash"], PASSWORD)

    [row] = audit_rows(data_engine)
    assert row["action"] == "auth.owner_bootstrapped"
    assert (row["entity_type"], row["user_id"], row["old_values"], row["reason"]) == (
        "user",
        None,
        None,
        None,
    )
    assert row["new_values"] == {
        "full_name": NAME,
        "email": EMAIL,
        "role": "OWNER",
        "is_active": True,
        "via": "cli",
    }
    # Neither the password nor its hash is shown, logged or audited.
    for seen in (out, err, caplog.text, str(row)):
        assert PASSWORD not in seen
        assert owner["password_hash"] not in seen
        assert "$argon2" not in seen


def test_password_from_stdin_drops_only_the_line_ending(
    settings: Settings, data_engine: Engine
) -> None:
    code, out, _ = run(settings, *DEFAULT_ARGS, "--password-stdin", stdin=f" {PASSWORD} \r\n")

    assert code == 0
    assert PASSWORD not in out
    assert verify_password_sync(users(data_engine)[0]["password_hash"], f" {PASSWORD} ")


# --- Invalid input: exit 1, nothing created, no password asked for ----------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["create-owner", "--email", "not-an-email", "--name", NAME],
        ["create-owner", "--email", EMAIL, "--name", "   "],
        ["create-owner", "--email", EMAIL, "--name", "x" * 121],
        ["create-owner", "--email", EMAIL, "--name", "Bell\x07"],
        ["create-owner", "--email", EMAIL, "--name", "Nul\x00"],
        ["create-owner", "--email", EMAIL, "--name", "Lone \ud800"],
        ["create-owner", "--email", EMAIL],
        ["create-owner", "--name", NAME],
        ["create-owner", "--email", EMAIL, "--name", NAME, "--password", PASSWORD],
        ["create-owner", "--email", EMAIL, "--name", NAME, f"--password={PASSWORD}"],
        ["create-owner", "--email", EMAIL, "--name", NAME, "--password-std"],
        ["create-owner", "--email", EMAIL, "--name", NAME, "--unknown"],
        ["delete-owner"],
        [],
    ],
    ids=[
        "bad-email",
        "blank-name",
        "long-name",
        "control-character",
        "nul",
        "lone-surrogate",
        "no-name",
        "no-email",
        "password-argument",
        "password-equals-argument",
        "abbreviated-option",
        "unknown-option",
        "unknown-command",
        "no-command",
    ],
)
def test_invalid_options_exit_1(
    settings: Settings, data_engine: Engine, args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = io.StringIO(), io.StringIO()

    code = cli.main(args, settings=settings, stdout=out, stderr=err, prompt=_no_prompt)

    assert code == 1
    assert users(data_engine) == [] and audit_rows(data_engine) == []
    shown = out.getvalue() + err.getvalue() + "".join(capsys.readouterr())
    assert PASSWORD not in shown


@pytest.mark.parametrize(
    ("args", "secrets"),
    [
        (["--password", "--my-secret-password"], ["my-secret-password"]),
        (["--password", "-secret"], ["-secret"]),
        (["--password", "-correct horse -battery staple"], ["correct", "horse", "battery"]),
        (["--password", "-correct", "horse", "-battery"], ["correct", "horse", "battery"]),
        (["--password=Zebra-quartz-91"], ["Zebra-quartz-91"]),
        (["--password=-correct horse -battery"], ["correct", "horse", "battery"]),
        (["--password-stdin=Zebra-quartz-91"], ["Zebra-quartz-91"]),
    ],
    ids=[
        "double-dash-value",
        "single-dash-value",
        "quoted-whitespace-value",
        "split-whitespace-value",
        "equals-value",
        "equals-whitespace-value",
        "value-for-a-flag",
    ],
)
def test_a_rejected_password_value_is_never_shown(
    settings: Settings,
    data_engine: Engine,
    args: list[str],
    secrets: list[str],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    out, err = io.StringIO(), io.StringIO()

    with caplog.at_level(logging.DEBUG):
        code = cli.main(
            [*DEFAULT_ARGS, *args], settings=settings, stdout=out, stderr=err, prompt=_no_prompt
        )

    assert code == 1
    assert users(data_engine) == [] and audit_rows(data_engine) == []
    shown = out.getvalue() + err.getvalue() + "".join(capsys.readouterr()) + caplog.text
    for secret in secrets:
        assert secret not in shown


@pytest.mark.parametrize(
    "args",
    [["s3cret-command"], ["-s3cret-command"], ["s3cret-command: expected one argument"]],
    ids=["word", "dashed", "looks-like-a-safe-message"],
)
def test_a_rejected_command_name_is_never_shown(
    settings: Settings,
    data_engine: Engine,
    args: list[str],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    out, err = io.StringIO(), io.StringIO()

    with caplog.at_level(logging.DEBUG):
        code = cli.main(args, settings=settings, stdout=out, stderr=err, prompt=_no_prompt)

    assert code == 1
    assert users(data_engine) == []
    shown = out.getvalue() + err.getvalue() + "".join(capsys.readouterr()) + caplog.text
    assert "s3cret" not in shown


def test_a_120_character_name_is_accepted(settings: Settings, data_engine: Engine) -> None:
    code, _, _ = run(
        settings, "create-owner", "--email", EMAIL, "--name", "x" * 120, prompts=[PASSWORD] * 2
    )

    assert code == 0
    assert users(data_engine)[0]["full_name"] == "x" * 120


@pytest.mark.parametrize(
    "prompts",
    [["x" * 11, "x" * 11], ["x" * 129, "x" * 129], [PASSWORD, PASSWORD + "!"], ["", ""]],
    ids=["too-short", "too-long", "mismatch", "empty"],
)
def test_bad_passwords_exit_1(settings: Settings, data_engine: Engine, prompts: list[str]) -> None:
    code, out, err = run(settings, prompts=prompts)

    assert code == 1
    assert "Nothing was changed" in err
    assert users(data_engine) == [] and audit_rows(data_engine) == []
    if prompts[0]:
        assert prompts[0] not in out + err


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, EOFError])
def test_aborting_at_the_prompt_exits_1(
    settings: Settings, data_engine: Engine, interrupt: type[BaseException]
) -> None:
    def abort(_: str) -> str:
        raise interrupt

    code, _, err = run(settings, prompts=abort)

    assert code == 1
    assert "Aborted. Nothing was changed." in err
    assert users(data_engine) == []


def test_empty_stdin_exits_1(settings: Settings, data_engine: Engine) -> None:
    code, _, err = run(settings, *DEFAULT_ARGS, "--password-stdin", stdin="")

    assert code == 1
    assert "No password was given" in err
    assert users(data_engine) == []


# --- Existing accounts ----------------------------------------------------------------------


def test_an_active_owner_means_nothing_to_do_without_a_prompt(
    settings: Settings, data_engine: Engine
) -> None:
    create_user(data_engine, email="first@example.com")
    before = users(data_engine)

    # Also with the existing owner's own email: still "nothing to do", never a change.
    for email in ("other@example.com", "FIRST@example.com"):
        code, out, err = run(settings, "create-owner", "--email", email, "--name", NAME)
        assert (code, out.strip(), err) == (0, cli.MESSAGE_OWNER_EXISTS, "")

    assert users(data_engine) == before
    assert audit_rows(data_engine) == []


def test_repeated_runs_create_one_owner(settings: Settings, data_engine: Engine) -> None:
    assert run(settings, prompts=[PASSWORD, PASSWORD])[0] == 0
    first = users(data_engine)

    # The second run must exit before asking for a password (run() fails if it asks).
    code, out, _ = run(settings)
    stdin_code, stdin_out, _ = run(settings, *DEFAULT_ARGS, "--password-stdin", stdin="")

    assert (code, out.strip()) == (0, cli.MESSAGE_OWNER_EXISTS)
    assert (stdin_code, stdin_out.strip()) == (0, cli.MESSAGE_OWNER_EXISTS)
    assert users(data_engine) == first
    assert len(audit_rows(data_engine)) == 1


def test_staff_do_not_count_as_owners(settings: Settings, data_engine: Engine) -> None:
    create_user(data_engine, email="staff@example.com", role=UserRole.INVENTORY_STAFF)
    [staff_before] = users(data_engine)

    code, _, _ = run(settings, prompts=[PASSWORD, PASSWORD])

    assert code == 0
    staff_after, owner = users(data_engine)
    assert staff_after == staff_before  # untouched
    assert (owner["email"], owner["role"]) == (EMAIL, "OWNER")


@pytest.mark.parametrize(
    ("role", "is_active"),
    [(UserRole.INVENTORY_STAFF, True), (UserRole.INVENTORY_STAFF, False), (UserRole.OWNER, False)],
    ids=["active-staff", "inactive-staff", "inactive-owner"],
)
def test_an_existing_accounts_email_is_never_reused(
    settings: Settings, data_engine: Engine, role: UserRole, is_active: bool
) -> None:
    create_user(data_engine, email=EMAIL, role=role, is_active=is_active)
    before = users(data_engine)

    code, out, err = run(settings, "create-owner", "--email", "OWNER@example.com", "--name", NAME)

    assert (code, out) == (1, "")
    assert cli.MESSAGE_EMAIL_IN_USE in err
    assert users(data_engine) == before  # never promoted, reactivated or changed
    assert audit_rows(data_engine) == []


def test_an_inactive_owner_does_not_block_a_new_owner(
    settings: Settings, data_engine: Engine
) -> None:
    create_user(data_engine, email="old@example.com", is_active=False)
    [old_before] = users(data_engine)

    code, _, _ = run(settings, prompts=[PASSWORD, PASSWORD])

    assert code == 0
    old_after, new_owner = users(data_engine)
    assert old_after == old_before  # stays inactive and unchanged
    assert (new_owner["email"], new_owner["role"], new_owner["is_active"]) == (EMAIL, "OWNER", True)


# --- Both conditions are re-checked under the owner lock -------------------------------------


def test_an_owner_created_after_the_precheck_wins(settings: Settings, data_engine: Engine) -> None:
    prompt = adds_user_on_confirmation(data_engine, email="faster@example.com")

    code, out, _ = run(settings, prompts=prompt)

    assert (code, out.strip()) == (0, cli.MESSAGE_OWNER_EXISTS)
    assert [u["email"] for u in users(data_engine)] == ["faster@example.com"]
    assert audit_rows(data_engine) == []


def test_an_email_taken_after_the_precheck_is_refused(
    settings: Settings, data_engine: Engine
) -> None:
    prompt = adds_user_on_confirmation(data_engine, email=EMAIL, role=UserRole.INVENTORY_STAFF)

    code, _, err = run(settings, prompts=prompt)

    assert code == 1
    assert cli.MESSAGE_EMAIL_IN_USE in err
    assert [u["role"] for u in users(data_engine)] == ["INVENTORY_STAFF"]
    assert audit_rows(data_engine) == []


def test_a_unique_violation_is_reported_as_email_in_use(
    settings: Settings, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row written by direct SQL bypasses the owner lock; the unique constraint still holds."""
    real_condition = bootstrap._blocking_condition
    calls = 0

    async def pre_check_only(*args: Any) -> bootstrap.BootstrapOutcome | None:
        nonlocal calls
        calls += 1
        return await real_condition(*args) if calls == 1 else None  # skip the locked re-check

    monkeypatch.setattr(bootstrap, "_blocking_condition", pre_check_only)
    prompt = adds_user_on_confirmation(data_engine, email=EMAIL, role=UserRole.INVENTORY_STAFF)

    code, _, err = run(settings, prompts=prompt)

    assert code == 1
    assert cli.MESSAGE_EMAIL_IN_USE in err
    assert [u["role"] for u in users(data_engine)] == ["INVENTORY_STAFF"]
    assert audit_rows(data_engine) == []


@pytest.mark.parametrize(
    ("user_id", "email", "error"),
    [
        ("owner", "second@example.com", "UniqueViolation"),  # pk_users, also unique
        ("fresh", "Not-Normalised@Example.com", "CheckViolation"),  # ck_users_email_normalised
    ],
    ids=["another-unique-constraint", "check-constraint"],
)
def test_other_integrity_violations_exit_2_without_database_details(
    settings: Settings,
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    user_id: str,
    email: str,
    error: str,
) -> None:
    async def violating_record(session: Any, *, entity_id: uuid.UUID, **_: object) -> None:
        await session.execute(
            text(
                "INSERT INTO users (id, full_name, email, password_hash, role) "
                "VALUES (:id, 'x', :email, 'password=hunter2', 'OWNER')"
            ),
            {"id": entity_id if user_id == "owner" else uuid.uuid4(), "email": email},
        )

    monkeypatch.setattr(bootstrap, "record", violating_record)

    code, out, err = run(settings, prompts=[PASSWORD, PASSWORD])

    assert (code, out) == (2, "")
    # The error type only: no SQL, parameters or driver message.
    assert err == f"Database error ({error}). Nothing was changed.\n"
    assert users(data_engine) == [] and audit_rows(data_engine) == []


def test_an_unexpected_audit_failure_exits_2_creates_nothing_and_shows_no_details(
    settings: Settings,
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sensitive = "audit failed: INSERT ... password=hunter2-SECRET host=db.internal"

    async def broken_record(*_: object, **__: object) -> None:
        raise RuntimeError(sensitive)

    monkeypatch.setattr(bootstrap, "record", broken_record)

    with caplog.at_level(logging.DEBUG):
        code, out, err = run(settings, prompts=[PASSWORD, PASSWORD])

    assert (code, out) == (2, "")
    assert err.startswith("Unexpected error (RuntimeError). Details are not shown")
    shown = out + err + "".join(capsys.readouterr()) + caplog.text
    for fragment in (sensitive, "hunter2-SECRET", "db.internal", "INSERT", "Traceback", PASSWORD):
        assert fragment not in shown
    assert users(data_engine) == []  # the insert was rolled back with the failed audit
    assert audit_rows(data_engine) == []


def test_the_engine_is_disposed_when_a_later_step_fails(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    disposed: list[bool] = []
    real_dispose = cli.Database.dispose

    async def tracking_dispose(self: Any) -> None:
        disposed.append(True)
        await real_dispose(self)

    async def failing_readiness(*_: object, **__: object) -> None:
        raise RuntimeError("readiness exploded")

    monkeypatch.setattr(cli.Database, "dispose", tracking_dispose)
    monkeypatch.setattr(cli, "check_readiness", failing_readiness)

    code, _, err = run(settings)

    assert code == 2
    assert "Unexpected error (RuntimeError)" in err and "exploded" not in err
    assert disposed == [True]


# --- Concurrency (spec 12.1, C11): real processes, real locks ----------------------------------


def _process_env(test_database_url: URL) -> dict[str, str]:
    """The environment for running the command as a process against the test database."""
    return {
        **os.environ,
        "ENVIRONMENT": "test",
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "POSTGRES_HOST": test_database_url.host or "",
        "POSTGRES_PORT": str(test_database_url.port or 5432),
        "POSTGRES_USER": test_database_url.username or "",
        "POSTGRES_PASSWORD": test_database_url.password or "",
        "POSTGRES_DB": test_database_url.database or "",
    }


def _start_process(test_database_url: URL, email: str) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", "app.modules.auth.cli", "create-owner"]
    process = subprocess.Popen(
        [*command, "--email", email, "--name", NAME, "--password-stdin"],
        cwd=BACKEND_ROOT,
        env=_process_env(test_database_url),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None
    process.stdin.write(PASSWORD + "\n")
    process.stdin.close()
    process.stdin = None  # already closed; communicate() must not flush it
    return process


def test_two_concurrent_runs_create_exactly_one_owner(
    test_database_url: URL, data_engine: Engine
) -> None:
    """Both runs pass the pre-check and queue on the owner lock (held here until both are seen
    waiting in pg_stat_activity); exactly one creates an owner, the other finds it."""
    holder = data_engine.connect()
    processes: list[subprocess.Popen[str]] = []
    try:
        holder.execute(text("SELECT pg_advisory_lock(1, 0)"))
        holder.commit()
        processes = [
            _start_process(test_database_url, "first@example.com"),
            _start_process(test_database_url, "second@example.com"),
        ]
        deadline = time.monotonic() + 60
        while _lock_waiters(data_engine, "pg_advisory_xact_lock") < 2:
            if time.monotonic() > deadline or any(p.poll() is not None for p in processes):
                raise AssertionError("both runs must reach the owner lock")
            time.sleep(0.05)
        holder.execute(text("SELECT pg_advisory_unlock_all()"))
        holder.commit()
        results = [process.communicate(timeout=60) for process in processes]
    finally:
        holder.close()
        for process in processes:
            if process.poll() is None:
                process.kill()

    assert [p.returncode for p in processes] == [0, 0], results
    messages = sorted(out.strip() for out, _ in results)
    assert messages[0] == cli.MESSAGE_OWNER_EXISTS
    assert messages[1].startswith("Owner created for ")
    owners = [u for u in users(data_engine) if u["role"] == "OWNER"]
    assert len(owners) == 1
    assert [r["action"] for r in audit_rows(data_engine)] == ["auth.owner_bootstrapped"]
    for out, err in results:
        assert PASSWORD not in out + err


def test_the_module_runs_as_a_command_and_refuses_bad_options(test_database_url: URL) -> None:
    """``python -m app.modules.auth.cli`` maps option errors to exit code 1, not argparse's 2."""
    command = [sys.executable, "-m", "app.modules.auth.cli", "create-owner", "--email", EMAIL]
    completed = subprocess.run(
        command, cwd=BACKEND_ROOT, capture_output=True, text=True, timeout=60, check=False
    )

    assert completed.returncode == 1
    assert "--name" in completed.stderr


def test_the_command_never_shows_a_password_passed_as_an_argument() -> None:
    command = [sys.executable, "-m", "app.modules.auth.cli", *DEFAULT_ARGS]
    completed = subprocess.run(
        [*command, "--password", "--my-secret-password"],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert completed.returncode == 1
    assert "my-secret-password" not in completed.stdout + completed.stderr


# Starts the command with a pseudo-terminal as its controlling terminal, as
# `docker compose exec` does, so getpass reads the real terminal and Ctrl-C arrives as SIGINT.
_ON_A_TERMINAL = (
    "import os, sys\n"
    "os.login_tty(os.open(sys.argv[1], os.O_RDWR))\n"
    "os.execv(sys.executable, [sys.executable, '-m', 'app.modules.auth.cli', *sys.argv[2:]])\n"
)


def _read_terminal_until(master: int, expected: bytes, seconds: float, seen: bytearray) -> None:
    deadline = time.monotonic() + seconds
    while expected not in seen:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"{expected!r} not shown; the terminal showed {bytes(seen)!r}")
        readable, _, _ = select.select([master], [], [], remaining)
        if readable:
            seen.extend(os.read(master, 1024))


@pytest.mark.skipif(not hasattr(os, "login_tty"), reason="needs a POSIX pseudo-terminal")
@pytest.mark.parametrize("at_prompt", ["Password: ", "Repeat password: "])
def test_one_ctrl_c_at_the_password_prompt_aborts_at_once(
    test_database_url: URL, data_engine: Engine, at_prompt: str
) -> None:
    """Real process on a real terminal. Under asyncio.run a first Ctrl-C used to be swallowed,
    so the prompt kept waiting (final review M1); now one Ctrl-C aborts within a few seconds."""
    typed = "typed-before-ctrl-c"
    master, terminal = os.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", _ON_A_TERMINAL, os.ttyname(terminal), *DEFAULT_ARGS],
        cwd=BACKEND_ROOT,
        env=_process_env(test_database_url),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    seen = bytearray()
    try:  # this end of the terminal stays open: reading `master` fails while none is open
        _read_terminal_until(master, b"Password: ", 60, seen)
        if at_prompt == "Repeat password: ":
            os.write(master, typed.encode() + b"\n")
            _read_terminal_until(master, b"Repeat password: ", 10, seen)
        os.write(master, b"\x03")  # one Ctrl-C
        try:
            code = process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            raise AssertionError("one Ctrl-C did not abort the command") from None
        _read_terminal_until(master, b"Aborted. Nothing was changed.", 5, seen)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)
        os.close(terminal)

    shown = bytes(seen).decode(errors="replace")
    assert code == 1, shown
    assert typed not in shown  # the prompt hides what is typed
    assert "Traceback" not in shown
    assert users(data_engine) == []
    assert audit_rows(data_engine) == []


# --- The database is not ready, or a lock is not obtained: exit 2, nothing created -----------


def test_unreachable_database_exits_2_without_credentials(
    make_settings: Callable[..., Settings], test_database_url: URL, data_engine: Engine
) -> None:
    unreachable = make_settings(postgres_host="127.0.0.1", postgres_port=1)

    code, out, err = run(unreachable)

    assert code == 2
    assert err.startswith("The database is unreachable (OperationalError).")
    shown = out + err
    assert "postgresql" not in shown.lower()
    # Neither the configured host and port nor the credentials appear in the output.
    assert unreachable.postgres_host and unreachable.postgres_host not in shown
    assert ":1" not in shown
    assert test_database_url.username and test_database_url.username not in shown
    if test_database_url.password:
        assert test_database_url.password not in shown
    assert users(data_engine) == []


def test_a_malformed_database_url_exits_2_without_showing_any_of_it() -> None:
    """Real subprocess: an unencoded "@" in the password makes the URL unparseable, and the
    parser's error message would repeat part of it (reproduced in the PR #2 review)."""
    url = "postgresql+psycopg://probeuser:pa@ss:wdSECRET@probehost.internal:5432/reorderly"
    env = {
        **os.environ,
        "ENVIRONMENT": "test",
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "DATABASE_URL": url,
    }
    completed = subprocess.run(
        [sys.executable, "-m", "app.modules.auth.cli", *DEFAULT_ARGS, "--password-stdin"],
        cwd=BACKEND_ROOT,
        env=env,
        input=PASSWORD + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    shown = completed.stdout + completed.stderr
    assert completed.returncode == 2, shown
    assert completed.stderr.strip() == cli.MESSAGE_BAD_DATABASE_CONFIG
    for fragment in (
        "wdSECRET",
        "pa@ss",
        "probeuser",
        "probehost",
        "5432",
        url,
        "Traceback",
        "ValueError",
        PASSWORD,
    ):
        assert fragment not in shown


def test_an_invalid_configuration_exits_2_naming_only_the_error_type() -> None:
    """Real subprocess, so the settings are read from the environment. pydantic's message
    names the settings and why they failed; none of it is shown (final review L1)."""
    env = {
        **os.environ,
        "ENVIRONMENT": "test",
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "POSTGRES_PASSWORD": "pw-SECRET-4711",
        "POSTGRES_PORT": "port-SECRET-0815",  # not a number: settings validation fails
    }
    env.pop("DATABASE_URL", None)
    completed = subprocess.run(
        [sys.executable, "-m", "app.modules.auth.cli", *DEFAULT_ARGS, "--password-stdin"],
        cwd=BACKEND_ROOT,
        env=env,
        input=PASSWORD + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    shown = completed.stdout + completed.stderr
    assert completed.returncode == 2, shown
    assert completed.stderr.strip() == cli.MESSAGE_BAD_CONFIG
    for fragment in ("SECRET", "4711", "0815", "postgres_port", "Traceback", PASSWORD):
        assert fragment.lower() not in shown.lower()


def test_database_not_at_the_latest_migration_exits_2(migrations_database_url: URL) -> None:
    run_alembic(migrations_database_url, "downgrade", "0001")
    try:
        code, _, err = run(settings_for(migrations_database_url))
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")

    assert code == 2
    assert "not at the latest migration" in err


def test_owner_lock_timeout_exits_2_and_creates_nothing(
    settings: Settings, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    holder = data_engine.connect()
    try:
        holder.execute(text("SELECT pg_advisory_lock(1, 0)"))
        holder.commit()
        code, _, err = run(settings, prompts=[PASSWORD, PASSWORD])
    finally:
        holder.execute(text("SELECT pg_advisory_unlock_all()"))
        holder.commit()
        holder.close()

    assert code == 2
    assert "lock not obtained in time" in err
    assert users(data_engine) == [] and audit_rows(data_engine) == []


def test_the_owner_lock_is_requested_exclusively(
    settings: Settings, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another connection holds the owner lock in *shared* mode. A shared request would be
    granted at once and the owner created; only an exclusive request has to wait and times out."""
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")
    holder = data_engine.connect()
    try:
        holder.execute(text("SELECT pg_advisory_lock_shared(1, 0)"))
        holder.commit()
        code, out, err = run(settings, prompts=[PASSWORD, PASSWORD])
    finally:
        holder.execute(text("SELECT pg_advisory_unlock_all()"))
        holder.commit()
        holder.close()

    assert (code, out) == (2, "")
    assert "lock not obtained in time" in err
    assert users(data_engine) == [] and audit_rows(data_engine) == []
    with data_engine.connect() as conn:  # the holder released the lock
        assert (
            conn.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 1")
            ).scalar_one()
            == 0
        )


def test_other_database_errors_exit_2_naming_only_the_error_type(
    settings: Settings, data_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def lost_connection(*_: object, **__: object) -> None:
        raise OperationalError("INSERT ...", {}, ConnectionError("password=hunter2 host=db"))

    monkeypatch.setattr(bootstrap, "create_first_owner", lost_connection)

    code, out, err = run(settings, prompts=[PASSWORD, PASSWORD])

    assert code == 2
    assert "Database error (ConnectionError). Nothing was changed." in err
    assert "hunter2" not in out + err and "INSERT" not in out + err
    assert users(data_engine) == []
