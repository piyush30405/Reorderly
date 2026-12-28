"""Access tokens, GET /auth/me and role checks (ADR 0006 A3, A6, A8)."""

import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
import pytest
from fastapi import APIRouter, Depends, FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.core.json_body import DecimalJSONRoute
from app.core.security import JWT_AUDIENCE, JWT_ISSUER, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import AuthenticatedUser, require_roles
from app.modules.auth.models import UserRole
from tests.auth_support import client_for, create_user, login
from tests.conftest import TEST_JWT_SECRET

ME = "/api/v1/auth/me"


def _add_role_routes(app: FastAPI) -> None:
    router = APIRouter(route_class=DecimalJSONRoute)

    owner = require_roles(UserRole.OWNER)
    either_role = require_roles(UserRole.OWNER, UserRole.INVENTORY_STAFF)

    @router.get("/owner-only")
    async def owner_only(user: Annotated[AuthenticatedUser, Depends(owner)]) -> dict[str, str]:
        return {"role": user.role.value}

    @router.get("/either")
    async def either(
        user: Annotated[AuthenticatedUser, Depends(either_role)],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    app.include_router(router, prefix="/_test")


@pytest.fixture
async def app(make_settings: Callable[..., Settings]) -> AsyncIterator[FastAPI]:
    application = create_app(make_settings())
    _add_role_routes(application)
    yield application
    await application.state.database.dispose()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with client_for(app) as http:
        yield http


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _forge(claims: dict, *, key: str = TEST_JWT_SECRET, algorithm: str = "HS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm)


def _claims(user_id: uuid.UUID, **overrides: object) -> dict:
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "sub": str(user_id),
        "role": "OWNER",
        "type": "access",
        "iat": now,
        "exp": now + 900,
        "jti": uuid.uuid4().hex,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


async def _token_for(client: AsyncClient) -> str:
    return (await login(client)).json()["access_token"]


def _assert_unauthorized(response: Response, code: str = "unauthorized") -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == code
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


# --- /auth/me ------------------------------------------------------------------------------------


async def test_me_returns_the_current_profile_from_the_database(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine, full_name="Asha Rao")
    token = await _token_for(client)

    response = await client.get(ME, headers=_bearer(token))

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "id": str(user_id),
        "full_name": "Asha Rao",
        "email": "owner@example.com",
        "role": "OWNER",
        "is_active": True,
    }
    assert "argon2" not in response.text


async def test_lowercase_bearer_scheme_is_accepted(
    client: AsyncClient, data_engine: Engine
) -> None:
    create_user(data_engine)
    token = await _token_for(client)

    assert (await client.get(ME, headers={"Authorization": f"bearer {token}"})).status_code == 200


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Bearer  x", "Basic dXNlcjpwYXNz", "Bearer a b", "Token x"],
    ids=["missing", "empty", "no-token", "blank-token", "two-spaces", "basic", "two-parts", "x"],
)
async def test_missing_or_malformed_authorization_is_401(
    client: AsyncClient, header: str | None
) -> None:
    headers = {} if header is None else {"Authorization": header}
    _assert_unauthorized(await client.get(ME, headers=headers))


async def test_an_oversized_authorization_header_is_refused_unparsed(client: AsyncClient) -> None:
    _assert_unauthorized(await client.get(ME, headers=_bearer("a" * 5000)))


async def test_expired_token_is_401_token_expired(
    client: AsyncClient, app: FastAPI, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    issued = create_access_token(
        user_id=user_id,
        role="OWNER",
        settings=app.state.settings,
        now=datetime.now(UTC) - timedelta(minutes=16),
    )

    _assert_unauthorized(await client.get(ME, headers=_bearer(issued.token)), "token_expired")


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "someone-else"},
        {"aud": "another-api"},
        {"aud": [JWT_AUDIENCE, "another-api"]},
        {"type": "refresh"},
        {"sub": None},
        {"role": None},
        {"type": None},
        {"iat": None},
        {"exp": None},
        {"jti": None},
        {"iss": None},
        {"aud": None},
        {"sub": "not-a-uuid"},
        {"sub": 42},
        {"role": 7},
        {"role": ["OWNER"]},
        {"jti": ""},
        {"exp": "tomorrow"},
        {"iat": "now"},
        {"iat": int(datetime.now(UTC).timestamp()) + 3600},  # issued in the future
        {"nbf": int(datetime.now(UTC).timestamp()) + 3600},
    ],
    ids=lambda overrides: next(iter(overrides)) + "=" + str(next(iter(overrides.values())))[:12],
)
async def test_tokens_with_bad_claims_are_refused(
    client: AsyncClient, data_engine: Engine, overrides: dict
) -> None:
    user_id = create_user(data_engine)

    _assert_unauthorized(
        await client.get(ME, headers=_bearer(_forge(_claims(user_id, **overrides))))
    )


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


# Values PyJWT 2.15 would coerce with int() and accept: numeric strings, floats and booleans.
# The fixed values are the review's; the "live" ones fall inside the validity window, so
# without the strict type check they would be accepted (200), not merely expired.
_BAD_TIMESTAMPS = {
    "iat": [
        "1790000000",
        1790000000.5,
        True,
        False,
        None,
        lambda: str(_now()),
        lambda: _now() + 0.5,
        lambda: float(_now()),
    ],
    "exp": [
        "1790000900",
        1790000900.5,
        True,
        False,
        None,
        lambda: str(_now() + 900),
        lambda: _now() + 900.5,
        lambda: float(_now() + 900),
    ],
    "nbf": [
        "1790000000",
        1790000000.5,
        True,
        False,
        None,
        lambda: str(_now() - 60),
        lambda: _now() - 59.5,
    ],
}


@pytest.mark.parametrize(
    ("claim", "value"),
    [(claim, value) for claim, values in _BAD_TIMESTAMPS.items() for value in values],
    ids=lambda item: item if isinstance(item, str) else "live" if callable(item) else repr(item),
)
async def test_timestamp_claims_must_be_json_integers(
    client: AsyncClient, data_engine: Engine, claim: str, value: object
) -> None:
    user_id = create_user(data_engine)
    value = value() if callable(value) else value
    # Correctly signed: only the claim's type is wrong. ("None" sends JSON null.)
    token = _forge({**_claims(user_id), claim: value})

    response = await client.get(ME, headers=_bearer(token))

    # unauthorized, never token_expired: a malformed timestamp is not read as a time.
    _assert_unauthorized(response)


async def test_integer_timestamps_including_a_past_nbf_are_accepted(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)

    for extra in ({}, {"nbf": _now() - 60}):
        token = _forge({**_claims(user_id), **extra})
        assert (await client.get(ME, headers=_bearer(token))).status_code == 200


async def test_expiry_and_future_issue_keep_their_responses(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    expired = _forge(_claims(user_id, iat=_now() - 1000, exp=_now() - 100))
    issued_in_the_future = _forge(_claims(user_id, iat=_now() + 3600))

    _assert_unauthorized(await client.get(ME, headers=_bearer(expired)), "token_expired")
    _assert_unauthorized(await client.get(ME, headers=_bearer(issued_in_the_future)))


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")  # forging HS512
async def test_forged_and_malformed_tokens_are_refused(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    valid = await _token_for(client)
    header, payload, signature = valid.split(".")
    flipped = signature[:-2] + ("AA" if not signature.endswith("AA") else "BB")

    for token in (
        f"{header}.{payload}.{flipped}",  # tampered signature
        _forge(_claims(user_id), key="a-different-secret-of-sufficient-length"),
        _forge(_claims(user_id), algorithm="HS512"),
        jwt.encode(_claims(user_id), None, algorithm="none"),  # unsigned
        f"{header}.{payload}",
        "not-a-jwt",
        "a.b.c",
    ):
        _assert_unauthorized(await client.get(ME, headers=_bearer(token)))


async def test_a_valid_token_for_a_user_who_does_not_exist_is_401(client: AsyncClient) -> None:
    _assert_unauthorized(await client.get(ME, headers=_bearer(_forge(_claims(uuid.uuid4())))))


async def test_a_deactivated_user_is_refused_at_once(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine)
    token = await _token_for(client)
    with data_engine.begin() as conn:
        conn.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": user_id})

    _assert_unauthorized(await client.get(ME, headers=_bearer(token)))
    _assert_unauthorized(await client.get("/_test/either", headers=_bearer(token)))


# --- Roles ---------------------------------------------------------------------------------------


async def test_role_checks(client: AsyncClient, data_engine: Engine) -> None:
    create_user(data_engine, email="owner@example.com", role=UserRole.OWNER)
    create_user(data_engine, email="staff@example.com", role=UserRole.INVENTORY_STAFF)
    owner = (await login(client, email="owner@example.com")).json()["access_token"]
    staff = (await login(client, email="staff@example.com")).json()["access_token"]

    _assert_unauthorized(await client.get("/_test/owner-only"))
    assert (await client.get("/_test/owner-only", headers=_bearer(owner))).status_code == 200
    forbidden = await client.get("/_test/owner-only", headers=_bearer(staff))
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "forbidden"
    assert (await client.get("/_test/either", headers=_bearer(staff))).json() == {
        "role": "INVENTORY_STAFF"
    }


async def test_the_database_role_overrides_a_stale_token_role(
    client: AsyncClient, data_engine: Engine
) -> None:
    user_id = create_user(data_engine, role=UserRole.OWNER)
    token = await _token_for(client)  # says OWNER
    with data_engine.begin() as conn:
        conn.execute(
            text("UPDATE users SET role = 'INVENTORY_STAFF' WHERE id = :id"), {"id": user_id}
        )

    assert (await client.get("/_test/owner-only", headers=_bearer(token))).status_code == 403
    assert (await client.get(ME, headers=_bearer(token))).json()["role"] == "INVENTORY_STAFF"


async def test_a_forged_role_claim_grants_nothing(client: AsyncClient, data_engine: Engine) -> None:
    user_id = create_user(data_engine, role=UserRole.INVENTORY_STAFF)
    # Correctly signed, but claiming OWNER: authorisation still uses the database role.
    token = _forge(_claims(user_id, role="OWNER"))

    assert (await client.get("/_test/owner-only", headers=_bearer(token))).status_code == 403


def test_require_roles_needs_a_role() -> None:
    with pytest.raises(ValueError):
        require_roles()
