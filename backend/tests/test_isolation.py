"""Guards for test isolation (Phase 2 specification, section 11)."""

import pytest
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from app.modules.auth.models import User, UserRole
from tests import conftest
from tests.conftest import run_alembic


def test_refuses_to_run_under_xdist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")

    with pytest.raises(pytest.exit.Exception, match="xdist"):
        conftest.pytest_configure(None)  # type: ignore[arg-type]


# The next two tests run in file order: the first commits a row, the second must not see it.


async def test_isolation_first_test_commits_a_user(db_session: AsyncSession) -> None:
    db_session.add(
        User(
            full_name="Left Behind",
            email="left@example.com",
            password_hash="not-a-real-hash",
            role=UserRole.OWNER,
        )
    )
    await db_session.commit()

    assert await db_session.scalar(select(func.count()).select_from(User)) == 1


async def test_isolation_next_test_sees_no_users(db_session: AsyncSession) -> None:
    assert await db_session.scalar(select(func.count()).select_from(User)) == 0


def test_reset_refuses_a_database_not_named_test(
    test_database_url: URL, category_snapshot: conftest.CategorySnapshot
) -> None:
    engine = create_engine(test_database_url.set(database="postgres"), poolclass=NullPool)
    try:
        with pytest.raises(RuntimeError, match="must end in '_test'"):
            conftest.reset_data_tables(engine, category_snapshot)
    finally:
        engine.dispose()


def test_reset_refuses_a_schema_that_is_not_at_head(
    migrations_database_url: URL, category_snapshot: conftest.CategorySnapshot
) -> None:
    engine: Engine = create_engine(migrations_database_url, poolclass=NullPool)
    try:
        run_alembic(migrations_database_url, "downgrade", "0001")
        with pytest.raises(RuntimeError, match="not at head"):
            conftest.reset_data_tables(engine, category_snapshot)
    finally:
        run_alembic(migrations_database_url, "upgrade", "head")
        engine.dispose()


def test_reset_refuses_an_empty_category_snapshot(data_engine: Engine) -> None:
    with pytest.raises(RuntimeError, match="category snapshot is empty"):
        conftest.reset_data_tables(data_engine, ())

    # Refused before anything was truncated: the seeded categories are still there.
    with data_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM product_categories")).scalar_one() == 6


# --- The category snapshot (specification 11, step 2) ----------------------------------------

SRS_DEFAULT_WINDOWS = {
    "Dairy": 2,
    "Bakery": 1,
    "Fruits and vegetables": 2,
    "Packaged food": 7,
    "Frozen food": 14,
    "Other": 7,
}


def test_the_category_snapshot_holds_the_srs_defaults(
    category_snapshot: conftest.CategorySnapshot,
) -> None:
    assert {row["name"]: row["expiry_warning_days"] for row in category_snapshot} == (
        SRS_DEFAULT_WINDOWS
    )
    assert len(category_snapshot) == len(SRS_DEFAULT_WINDOWS)
    assert set(category_snapshot[0]) == set(conftest.CATEGORY_COLUMNS)


# The next two tests run in file order: the first changes the categories and adds a product,
# the second must see the snapshot again, with its original ids, and no product.


def test_isolation_first_test_changes_categories_and_adds_a_product(data_engine: Engine) -> None:
    with data_engine.begin() as conn:
        dairy = conn.execute(
            text("SELECT id FROM product_categories WHERE name = 'Dairy'")
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO products (category_id, sku, name, unit, selling_price, cost_price) "
                "VALUES (:category, 'MILK-1L', 'Milk 1 L', 'PIECE', 60.00, 50.00)"
            ),
            {"category": dairy},
        )
        conn.execute(text("UPDATE product_categories SET expiry_warning_days = 30"))
        conn.execute(
            text("INSERT INTO product_categories (name, expiry_warning_days) VALUES ('Spices', 90)")
        )


def test_isolation_next_test_sees_the_snapshot_with_its_original_ids(
    data_engine: Engine, category_snapshot: conftest.CategorySnapshot
) -> None:
    with data_engine.connect() as conn:
        categories = conftest.read_categories(conn)
        products = conn.execute(text("SELECT count(*) FROM products")).scalar_one()

    assert categories == sorted(category_snapshot, key=lambda row: row["id"])
    assert products == 0
