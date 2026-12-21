"""Real PostgreSQL connection with a password full of URL-reserved characters (H2).

Creates a throwaway login role on the test server, connects through ``Settings`` exactly as
the application does, and drops the role again.
"""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.database import Database
from tests.conftest import settings_for

ROLE = "reorderly_special_pw_test"
# No single quote: it is embedded in a SQL string literal below (CREATE ROLE does not
# accept bind parameters). Everything that breaks a hand-built URL is included.
PASSWORD = "p@ss:w/rd#?%&=+ é$"


@pytest.fixture
async def special_password_role(test_database_url: URL) -> AsyncIterator[str]:
    admin = create_async_engine(test_database_url)
    try:
        # exec_driver_sql: sqlalchemy.text() would parse ":w" in the password as a bind
        # parameter. psycopg still formats the statement, so a literal "%" is written "%%".
        escaped = PASSWORD.replace("%", "%%")
        async with admin.begin() as conn:
            await conn.exec_driver_sql(f"DROP ROLE IF EXISTS {ROLE}")
            await conn.exec_driver_sql(f"CREATE ROLE {ROLE} LOGIN PASSWORD '{escaped}'")
        yield ROLE
    finally:
        async with admin.begin() as conn:
            await conn.exec_driver_sql(f"DROP ROLE IF EXISTS {ROLE}")
        await admin.dispose()


async def test_connects_with_special_character_password(
    test_database_url: URL, special_password_role: str
) -> None:
    settings = settings_for(
        test_database_url, postgres_user=special_password_role, postgres_password=PASSWORD
    )
    database = Database(settings)
    try:
        async with database.engine.connect() as conn:
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
    finally:
        await database.dispose()

    assert current_user == special_password_role
