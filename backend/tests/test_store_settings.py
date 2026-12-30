"""``GET /settings/store`` (M8.5; Phase 2 specification sections 4, 8 and 9; ADR 0006, ADR 0007).

Any signed-in user reads the store's timezone, currency and display locale; nobody changes
them through the API; reading them touches no table, lock or audit row.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import Engine

from app.core.security import create_access_token
from app.modules.auth.models import UserRole
from app.modules.settings.schemas import StoreSettings
from tests.auth_support import audit_rows
from tests.catalogue_support import bearer, create_actor, holding_owner_lock, token_for
from tests.conftest import ClientFactory

STORE = "/api/v1/settings/store"
DEFAULTS = {"timezone": "Asia/Kolkata", "currency": "INR", "locale": "en-IN"}


@pytest.fixture
async def client_and_settings(make_client: ClientFactory) -> tuple[AsyncClient, object]:
    app, client = await make_client()
    return client, app.state.settings


@pytest.mark.parametrize("role", [UserRole.OWNER, UserRole.INVENTORY_STAFF])
async def test_both_roles_read_the_configured_settings(
    client_and_settings: tuple[AsyncClient, object], data_engine: Engine, role: UserRole
) -> None:
    client, settings = client_and_settings
    user = create_actor(data_engine, role=role)

    response = await client.get(STORE, headers=bearer(token_for(user, role, settings)))

    assert response.status_code == 200, response.text
    assert response.json() == DEFAULTS
    StoreSettings.model_validate(response.json())


async def test_the_values_come_from_the_deployment_configuration(
    make_client: ClientFactory, make_settings, data_engine: Engine
) -> None:
    app, client = await make_client(make_settings(store_timezone="UTC"))
    user = create_actor(data_engine, role=UserRole.INVENTORY_STAFF)

    response = await client.get(
        STORE, headers=bearer(token_for(user, UserRole.INVENTORY_STAFF, app.state.settings))
    )

    assert response.json() == DEFAULTS | {"timezone": "UTC"}


async def test_callers_who_are_not_signed_in_get_401(
    client_and_settings: tuple[AsyncClient, object], data_engine: Engine
) -> None:
    client, settings = client_and_settings
    inactive = create_actor(data_engine, is_active=False)
    expired = create_access_token(
        user_id=create_actor(data_engine),
        role=UserRole.OWNER.value,
        settings=settings,
        now=datetime.now(UTC) - timedelta(minutes=16),
    ).token
    cases = {
        "anonymous": ({}, "unauthorized"),
        "malformed": ({"Authorization": "Bearer not-a-token"}, "unauthorized"),
        "wrong_scheme": (
            {"Authorization": f"Basic {token_for(inactive, UserRole.OWNER, settings)}"},
            "unauthorized",
        ),
        "expired": (bearer(expired), "token_expired"),
        "deactivated": (bearer(token_for(inactive, UserRole.OWNER, settings)), "unauthorized"),
        "unknown_user": (bearer(token_for(uuid.uuid4(), UserRole.OWNER, settings)), "unauthorized"),
    }

    for case, (headers, code) in cases.items():
        response = await client.get(STORE, headers=headers)
        assert response.status_code == 401, case
        assert response.json()["error"]["code"] == code, case
        assert "timezone" not in response.text, case


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_nothing_can_change_the_settings(
    client_and_settings: tuple[AsyncClient, object], data_engine: Engine, method: str
) -> None:
    client, settings = client_and_settings
    owner = create_actor(data_engine)

    response = await client.request(
        method,
        STORE,
        json={"timezone": "UTC"},
        headers=bearer(token_for(owner, UserRole.OWNER, settings)),
    )

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


async def test_reading_takes_no_owner_lock_and_writes_nothing(
    client_and_settings: tuple[AsyncClient, object],
    data_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, settings = client_and_settings
    owner = create_actor(data_engine)
    # A request that tried to take the owner lock would wait 200 ms, then answer 503.
    monkeypatch.setattr("app.core.locks.LOCK_TIMEOUT", "200ms")

    with holding_owner_lock(data_engine, exclusive=True):
        response = await client.get(
            STORE, headers=bearer(token_for(owner, UserRole.OWNER, settings))
        )

    assert response.status_code == 200, response.text
    assert audit_rows(data_engine) == []
