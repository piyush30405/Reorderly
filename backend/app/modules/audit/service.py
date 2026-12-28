"""Audit logging (docs/adr/0006 "Audit (A11)").

``record`` writes in the **caller's** transaction, so an audit row is committed or rolled
back together with the change it describes. It never commits or rolls back.

Passwords, password hashes and tokens must never reach the audit log. The metadata contract
is **fail-closed**:

* each action has an allowlist of keys (``ALLOWED_KEYS``), taken from ADR 0006 and the
  Phase 2 specification; any other key is refused, wherever it appears;
* values are flat scalars: nested objects and lists are refused, so nothing can hide
  below an allowed key;
* ``reason`` is accepted only for the events that take one (specification section 7);
* as a second line of defence, text that looks like a JWT or an Argon2 hash is refused in
  any value and in ``reason``.

A random refresh token cannot be recognised by its shape, so the allowlist is the real
protection: extending it is a deliberate, reviewed code change.
"""

import re
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from ipaddress import IPv4Address, IPv6Address
from types import MappingProxyType
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog


class AuditAction(StrEnum):
    AUTH_LOGIN_SUCCEEDED = "auth.login_succeeded"
    AUTH_LOGIN_FAILED = "auth.login_failed"
    AUTH_LOGIN_RATE_LIMITED = "auth.login_rate_limited"
    AUTH_LOGOUT = "auth.logout"
    AUTH_REFRESH_REUSE_DETECTED = "auth.refresh_reuse_detected"
    AUTH_OWNER_BOOTSTRAPPED = "auth.owner_bootstrapped"
    AUTH_OPERATOR_PASSWORD_RESET = "auth.operator_password_reset"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"
    USER_DEACTIVATED = "user.deactivated"
    USER_REACTIVATED = "user.reactivated"
    USER_PASSWORD_RESET = "user.password_reset"
    CATEGORY_CREATED = "category.created"
    CATEGORY_UPDATED = "category.updated"
    PRODUCT_CREATED = "product.created"
    PRODUCT_UPDATED = "product.updated"
    PRODUCT_DEACTIVATED = "product.deactivated"
    PRODUCT_REACTIVATED = "product.reactivated"


# Authentication events record the client IP address only (ADR 0006 "Audit (A11)"). Never
# the raw User-Agent header (it may contain a password), never the attempted email (owner
# decision Q3), never a password or token.
_REQUEST_CONTEXT = frozenset({"ip_address"})
_USER_FIELDS = frozenset({"full_name", "email", "role", "is_active"})
_CATEGORY_FIELDS = frozenset({"name", "expiry_warning_days"})
_PRODUCT_FIELDS = frozenset(
    {
        "category_id",
        "sku",
        "name",
        "description",
        "unit",
        "selling_price",
        "cost_price",
        "reorder_level",
        "is_active",
    }
)

ALLOWED_KEYS: Mapping[AuditAction, frozenset[str]] = MappingProxyType(
    {
        AuditAction.AUTH_LOGIN_SUCCEEDED: _REQUEST_CONTEXT,
        AuditAction.AUTH_LOGIN_FAILED: _REQUEST_CONTEXT,
        AuditAction.AUTH_LOGIN_RATE_LIMITED: _REQUEST_CONTEXT,
        # token_state: "used" when an already-used token ends the session (ADR 0006 "Logout").
        AuditAction.AUTH_LOGOUT: _REQUEST_CONTEXT | {"token_state"},
        AuditAction.AUTH_REFRESH_REUSE_DETECTED: _REQUEST_CONTEXT,
        AuditAction.AUTH_OWNER_BOOTSTRAPPED: _USER_FIELDS | {"via"},
        # {"via": "cli", "sessions_revoked": n} (ADR 0006 "Operator password recovery").
        AuditAction.AUTH_OPERATOR_PASSWORD_RESET: frozenset({"via", "sessions_revoked"}),
        AuditAction.USER_CREATED: _USER_FIELDS,
        AuditAction.USER_UPDATED: frozenset({"full_name", "role"}),  # name/role (ADR 0006)
        AuditAction.USER_DEACTIVATED: frozenset({"is_active", "sessions_revoked"}),
        AuditAction.USER_REACTIVATED: frozenset({"is_active"}),
        AuditAction.USER_PASSWORD_RESET: frozenset({"sessions_revoked"}),
        AuditAction.CATEGORY_CREATED: _CATEGORY_FIELDS,
        AuditAction.CATEGORY_UPDATED: _CATEGORY_FIELDS,
        AuditAction.PRODUCT_CREATED: _PRODUCT_FIELDS,
        AuditAction.PRODUCT_UPDATED: _PRODUCT_FIELDS - {"is_active"},  # PATCH cannot change it
        AuditAction.PRODUCT_DEACTIVATED: frozenset({"is_active"}),
        AuditAction.PRODUCT_REACTIVATED: frozenset({"is_active"}),
    }
)

# Only these events carry a reason: the optional deactivate/reactivate body (spec section 7).
REASON_ACTIONS = frozenset({AuditAction.PRODUCT_DEACTIVATED, AuditAction.PRODUCT_REACTIVATED})
MAX_REASON_LENGTH = 500

# Key names that may never be audited, whatever an allowlist says. Checked when this module
# is imported, so a future allowlist edit cannot quietly admit one.
_SECRET_KEY_NAMES = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "token_hash",
        "jwt",
        "authorization",
        "cookie",
    }
)
_SECRET_KEY_PARTS = ("password", "secret")

# Shapes of our own credentials, refused in any audited text.
_SECRET_TEXT = (
    re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"),  # a JWT
    re.compile(r"\$argon2(?:id|i|d)\$"),  # an Argon2 password hash
)


def looks_like_credential(text: str) -> bool:
    """Whether ``text`` contains something shaped like a JWT or an Argon2 hash.

    Callers that audit text they do not control (such as a User-Agent header) redact it
    when this is true, so a crafted value cannot make ``record`` refuse the event.
    """
    return any(pattern.search(text) for pattern in _SECRET_TEXT)


def is_secret_key(key: str) -> bool:
    folded = key.casefold()
    return folded in _SECRET_KEY_NAMES or any(part in folded for part in _SECRET_KEY_PARTS)


def _check_allowlists() -> None:
    missing = set(AuditAction) - set(ALLOWED_KEYS)
    if missing:
        raise RuntimeError(f"Audit actions without an allowlist: {sorted(missing)}")
    for action, keys in ALLOWED_KEYS.items():
        secret = sorted(key for key in keys if is_secret_key(key))
        if secret:
            raise RuntimeError(f"Allowlist for {action.value} admits secret keys: {secret}")


_check_allowlists()


def _refuse_secret_text(text: str, where: str) -> str:
    if any(pattern.search(text) for pattern in _SECRET_TEXT):
        # Never echo the text itself.
        raise ValueError(f"{where} looks like a credential and must not be audited")
    return text


def _scalar(value: Any, where: str) -> Any:
    """Convert one value to a JSON scalar. Errors name types and keys, never values."""
    if isinstance(value, Enum):  # before str/int: StrEnum and IntEnum subclass them
        return _scalar(value.value, where)
    if isinstance(value, str):
        return _refuse_secret_text(value, where)
    if value is None or isinstance(value, int):  # bool is an int
        return value
    if isinstance(value, Decimal):
        return str(value)  # never float: quantities and money stay exact
    if isinstance(value, datetime):  # before date: datetime subclasses it
        if value.utcoffset() is None:
            raise ValueError(f"{where}: audit datetimes must be timezone-aware")
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID | IPv4Address | IPv6Address):
        return str(value)
    if isinstance(value, Mapping | list | tuple | set | frozenset):
        raise TypeError(f"{where}: audit values must be flat, not a {type(value).__name__}")
    raise TypeError(f"{where}: cannot store a {type(value).__name__} in the audit log")


def _metadata(values: Mapping[str, Any], action: AuditAction, field: str) -> dict[str, Any]:
    allowed = ALLOWED_KEYS[action]
    result: dict[str, Any] = {}
    for key, value in values.items():
        if not isinstance(key, str):
            raise TypeError(f"{field}: keys must be strings, not {type(key).__name__}")
        if key not in allowed:
            raise ValueError(f"{field}: key {key!r} is not allowed for {action.value}")
        result[key] = _scalar(value, f"{field}[{key!r}]")
    return result


async def record(
    session: AsyncSession,
    *,
    action: AuditAction,
    entity_type: str,
    entity_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
    old_values: Mapping[str, Any] | None = None,
    new_values: Mapping[str, Any] | None = None,
    reason: str | None = None,
) -> AuditLog:
    """Add an audit row to the caller's session and flush it.

    The **caller owns the transaction**: this never begins, commits or rolls back one, and
    opens no other session or connection. The row becomes permanent only when the caller
    commits. The flush surfaces constraint errors immediately.

    Raises ``ValueError`` or ``TypeError``, before the session is touched, for metadata that
    breaks the contract described in the module docstring.
    """
    action = AuditAction(action)
    old = None if old_values is None else _metadata(old_values, action, "old_values")
    new = None if new_values is None else _metadata(new_values, action, "new_values")
    if reason is not None:
        if action not in REASON_ACTIONS:
            raise ValueError(f"{action.value} does not take a reason")
        if len(reason) > MAX_REASON_LENGTH:
            raise ValueError(f"reason must be at most {MAX_REASON_LENGTH} characters")
        _refuse_secret_text(reason, "reason")

    entry = AuditLog(
        user_id=actor_id,
        action=action.value,
        entity_type=entity_type,
        entity_id=entity_id,
        old_values=old,
        new_values=new,
        reason=reason,
    )
    session.add(entry)
    await session.flush()
    return entry


def changed_fields(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Old and new values of only the keys that differ (for update events)."""
    missing = object()
    changed = [
        key for key in {**before, **after} if before.get(key, missing) != after.get(key, missing)
    ]
    return (
        {key: before[key] for key in changed if key in before},
        {key: after[key] for key in changed if key in after},
    )
