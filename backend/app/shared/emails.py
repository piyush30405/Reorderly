"""Email normalisation and lightweight structural validation (no dependency).

ASCII only, so that Python's ``lower()`` and PostgreSQL's ``lower()`` always agree.
"""

import re
from typing import Annotated

from pydantic import AfterValidator

MAX_EMAIL_LENGTH = 254
MAX_LOCAL_PART_LENGTH = 64

_ATOM = r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LOCAL_PART = re.compile(rf"{_ATOM}(?:\.{_ATOM})*")  # no leading/trailing/double dots
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")


class InvalidEmailError(ValueError):
    pass


def normalize_email(raw: str) -> str:
    return raw.strip().lower()


def validate_email(raw: str) -> str:
    """Return the normalised address, or raise ``InvalidEmailError``."""
    # Checked before lower-casing: some non-ASCII letters lower-case to ASCII ones.
    if not raw.strip().isascii():
        raise InvalidEmailError("Email address must contain only ASCII characters")
    email = normalize_email(raw)
    local, _, domain = email.partition("@")
    if (
        len(email) > MAX_EMAIL_LENGTH
        or len(local) > MAX_LOCAL_PART_LENGTH
        or not _LOCAL_PART.fullmatch(local)
        or not _DOMAIN.fullmatch(domain)  # also rejects a second "@"
    ):
        raise InvalidEmailError("Enter a valid email address")
    return email


EmailAddress = Annotated[str, AfterValidator(validate_email)]
