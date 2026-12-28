"""Operator commands (docs/adr/0006 "Owner bootstrap and first login").

    docker compose exec backend python -m app.modules.auth.cli create-owner \\
        --email owner@example.com --name "Store Owner"

The password is read from a hidden prompt (twice) or, with ``--password-stdin``, from one line
of standard input. It is never accepted as an argument, printed or logged.

Exit codes:

- 0: the owner was created, or an active owner already exists (nothing to do).
- 1: invalid options or input, an email that belongs to an existing account, or aborted
  (Ctrl-C or end of input at the prompt).
- 2: the command could not run safely: invalid backend configuration (including a malformed
  database URL), database unreachable, not at the latest migration, a lock not obtained in
  time, any other database error, or an unexpected error. Running it again is safe.

Nothing is changed unless the exit code is 0 and the output says the owner was created.
Error output names at most an exception type: never its message, a traceback, SQL, the
database URL or any credential.
"""

import argparse
import asyncio
import contextlib
import getpass
import signal
import sys
import threading
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from typing import NoReturn, TextIO

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.locks import is_lock_timeout
from app.core.migrations import expected_head_revisions
from app.core.security import PasswordPolicyError, check_password_policy, hash_password
from app.modules.auth import bootstrap
from app.modules.auth.bootstrap import BootstrapOutcome
from app.modules.health.service import check_readiness
from app.shared.emails import InvalidEmailError, validate_email
from app.shared.text import SafeText

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_NOT_READY = 2

MAX_FULL_NAME_LENGTH = 120  # users.full_name is varchar(120)
EMAIL_CONSTRAINT = "uq_users_email"
UNIQUE_VIOLATION = "23505"  # PostgreSQL SQLSTATE

MESSAGE_OWNER_EXISTS = "An active owner already exists; nothing to do."
MESSAGE_EMAIL_IN_USE = (
    "This email belongs to an existing account. create-owner never changes existing "
    "accounts; use another email."
)
MESSAGE_BAD_CONFIG = (
    "The backend configuration is invalid (ValidationError). Details are not shown, as they "
    "may contain credentials. Check the backend's environment settings (see .env.example). "
    "Nothing was changed."
)
MESSAGE_BAD_DATABASE_CONFIG = (
    "The database configuration is invalid (details not shown, as they may contain "
    "credentials). Check DATABASE_URL or the POSTGRES_* settings. Nothing was changed."
)

Prompt = Callable[[str], str]


def _safe_option_error(message: str) -> str:
    """argparse's messages repeat what was typed, which may be a password. Only messages made
    of this program's own option names are passed on; all others are replaced."""
    if message.startswith("the following arguments are required: ") or (
        message.startswith("argument ") and message.endswith(": expected one argument")
    ):
        return message
    if message.startswith("argument command: invalid choice: "):
        return "unknown command; choose from: create-owner"
    if message.startswith("unrecognized arguments: "):
        return (
            "unrecognized arguments (not shown). The password is never accepted as an "
            "argument; use the prompt or --password-stdin."
        )
    return "invalid arguments (not shown)."


class _ArgumentParser(argparse.ArgumentParser):
    """argparse exits with 2 on bad options; here 2 means "database not ready", so use 1."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_INVALID, f"{self.prog}: error: {_safe_option_error(message)}\n")


def build_parser() -> argparse.ArgumentParser:
    # allow_abbrev=False: otherwise "--password <secret>" would be taken as an abbreviation
    # of --password-stdin, and the secret would sit in the shell history and process list.
    parser = _ArgumentParser(
        prog="python -m app.modules.auth.cli",
        description="Reorderly operator commands.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)
    create_owner = commands.add_parser(
        "create-owner",
        help="Create the first owner account, if no active owner exists.",
        allow_abbrev=False,
    )
    create_owner.add_argument("--email", required=True, help="The owner's sign-in email.")
    create_owner.add_argument("--name", required=True, help="The owner's full name.")
    create_owner.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from one line of standard input instead of a prompt.",
    )
    return parser


class _Refused(Exception):
    """Input that cannot be used. The message is safe to show and never contains a secret."""


def _validated_name(raw: str) -> str:
    name = raw.strip()
    if not name:
        raise _Refused("The name must not be empty.")
    if len(name) > MAX_FULL_NAME_LENGTH:
        raise _Refused(f"The name must be at most {MAX_FULL_NAME_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in name):
        raise _Refused("The name must not contain control characters.")
    try:
        return TypeAdapter(SafeText).validate_python(name)
    except ValidationError:
        raise _Refused("The name contains characters that cannot be stored.") from None


@contextlib.contextmanager
def _ctrl_c_interrupts() -> Iterator[None]:
    """Make one Ctrl-C interrupt a blocking prompt.

    ``asyncio.run`` replaces Python's Ctrl-C handler: a first Ctrl-C only cancels the main
    task, which cannot take effect while a synchronous prompt blocks the event loop, so the
    prompt kept waiting until a second Ctrl-C. Python's default handler is restored for the
    prompt alone, so a single Ctrl-C raises ``KeyboardInterrupt`` at once. A handler that is
    not Python's own (ignored or the OS default) is left alone, and signal handlers can only
    be changed in the main thread.
    """
    previous = signal.getsignal(signal.SIGINT)
    if (
        threading.current_thread() is not threading.main_thread()
        or not callable(previous)
        or previous is signal.default_int_handler
    ):
        yield
        return
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _read_password(*, from_stdin: bool, stdin: TextIO, prompt: Prompt) -> str:
    if from_stdin:
        line = stdin.readline()
        if not line:
            raise _Refused("No password was given on standard input.")
        return line.removesuffix("\n").removesuffix("\r")
    first = prompt("Password: ")
    if prompt("Repeat password: ") != first:
        raise _Refused("The two passwords do not match.")
    return first


def _database_problem(exc: BaseException) -> str:
    # Only the error type: driver messages can contain host names, users or URLs.
    orig = getattr(exc, "orig", None)
    return type(orig).__name__ if orig is not None else type(exc).__name__


def _is_duplicate_email(exc: SQLAlchemyError) -> bool:
    """Whether ``exc`` is a violation of the unique email constraint and of nothing else."""
    if not isinstance(exc, IntegrityError):
        return False
    orig = exc.orig  # psycopg's error: SQLSTATE, and the constraint name in its diagnostics
    diag = getattr(orig, "diag", None)
    return (
        getattr(orig, "sqlstate", None) == UNIQUE_VIOLATION
        and getattr(diag, "constraint_name", None) == EMAIL_CONSTRAINT
    )


async def _create_owner(
    settings: Settings,
    *,
    email: str,
    full_name: str,
    from_stdin: bool,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    prompt: Prompt,
) -> int:
    def fail(code: int, message: str) -> int:
        print(message, file=stderr)
        return code

    try:
        # Builds the database URL. A malformed one (for example a password with an unencoded
        # "@") raises an error whose message repeats part of the URL, so none of it is shown.
        database = Database(settings)
    except Exception:
        return fail(EXIT_NOT_READY, MESSAGE_BAD_DATABASE_CONFIG)

    # From here on the engine exists, so it is disposed of whatever happens next.
    try:
        readiness = await check_readiness(
            database.engine, expected_head_revisions(), settings.readiness_timeout_seconds
        )
        if readiness.checks.database.status != "ok":
            return fail(
                EXIT_NOT_READY,
                f"The database is unreachable ({readiness.checks.database.error}). "
                "Start the stack (docker compose up) and try again. Nothing was changed.",
            )
        if readiness.status != "ready":
            return fail(
                EXIT_NOT_READY,
                "The database is not at the latest migration. Apply migrations "
                "(docker compose exec backend alembic upgrade head) and try again. "
                "Nothing was changed.",
            )

        async with database.session_factory() as session:
            blocked = await bootstrap.precheck(session, email=email)
            if blocked is BootstrapOutcome.ACTIVE_OWNER_EXISTS:
                print(MESSAGE_OWNER_EXISTS, file=stdout)
                return EXIT_OK
            if blocked is BootstrapOutcome.EMAIL_IN_USE:
                return fail(EXIT_INVALID, MESSAGE_EMAIL_IN_USE)

            # No transaction is open from here until the locked insert.
            try:
                with _ctrl_c_interrupts():
                    password = _read_password(from_stdin=from_stdin, stdin=stdin, prompt=prompt)
                check_password_policy(password)
            except (_Refused, PasswordPolicyError) as exc:
                return fail(EXIT_INVALID, f"{exc} Nothing was changed.")
            password_hash = await hash_password(password)
            del password

            result = await bootstrap.create_first_owner(
                session, email=email, full_name=full_name, password_hash=password_hash
            )
    except SQLAlchemyError as exc:
        # A duplicate email written without the owner lock, for example by direct SQL.
        if _is_duplicate_email(exc):
            return fail(EXIT_INVALID, MESSAGE_EMAIL_IN_USE)
        if is_lock_timeout(exc):
            return fail(
                EXIT_NOT_READY,
                "Another account change is in progress (lock not obtained in time). "
                "Try again. Nothing was changed.",
            )
        return fail(
            EXIT_NOT_READY,
            f"Database error ({_database_problem(exc)}). Nothing was changed.",
        )
    except OSError as exc:
        return fail(EXIT_NOT_READY, f"Database error ({type(exc).__name__}). Nothing was changed.")
    finally:
        await database.dispose()

    if result.outcome is BootstrapOutcome.ACTIVE_OWNER_EXISTS:
        print(MESSAGE_OWNER_EXISTS, file=stdout)
        return EXIT_OK
    if result.outcome is BootstrapOutcome.EMAIL_IN_USE:
        return fail(EXIT_INVALID, MESSAGE_EMAIL_IN_USE)
    print(
        f"Owner created for {email}. Sign in with this email and the password you entered.",
        file=stdout,
    )
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    prompt: Prompt = getpass.getpass,
) -> int:
    """Run a command and return its exit code. Parameters other than ``argv`` exist for tests."""
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # --help, or an option error (already mapped to 1)
        return int(exc.code or 0)

    try:
        email = validate_email(args.email)
        full_name = _validated_name(args.name)
    except InvalidEmailError:
        print("Enter a valid email address. Nothing was changed.", file=stderr)
        return EXIT_INVALID
    except _Refused as exc:
        print(f"{exc} Nothing was changed.", file=stderr)
        return EXIT_INVALID

    try:
        settings = settings or get_settings()
    except ValidationError:
        print(MESSAGE_BAD_CONFIG, file=stderr)
        return EXIT_NOT_READY
    # SQL echo would print the password hash; this command never echoes SQL.
    settings = settings.model_copy(update={"database_echo": False})

    try:
        return asyncio.run(
            _create_owner(
                settings,
                email=email,
                full_name=full_name,
                from_stdin=args.password_stdin,
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
                prompt=prompt,
            )
        )
    except (KeyboardInterrupt, EOFError):
        print("\nAborted. Nothing was changed.", file=stderr)
        return EXIT_INVALID
    except Exception as exc:
        # Last resort. The message and traceback could contain SQL, parameters or
        # credentials, so only the type is shown. A failure before the commit rolls back
        # everything; re-running is safe because an existing owner means "nothing to do".
        print(
            f"Unexpected error ({type(exc).__name__}). Details are not shown, as they may "
            "contain sensitive data. Running the command again is safe.",
            file=stderr,
        )
        return EXIT_NOT_READY


if __name__ == "__main__":
    raise SystemExit(main())
