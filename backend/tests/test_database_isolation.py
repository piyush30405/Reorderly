"""The application's transactions run at READ COMMITTED (ADR 0006 "Lock strategy"; PR #4 review).

The owner re-check and other locked re-reads rely on each statement seeing what was committed
while it waited for a lock. Under REPEATABLE READ a demotion committed during the wait could stay
invisible, so the engine pins the level instead of inheriting the server's default.
"""

from sqlalchemy import event, text

from tests.conftest import ClientFactory


async def test_application_sessions_run_at_read_committed(make_client: ClientFactory) -> None:
    app, _ = await make_client()

    async with app.state.database.session_factory() as session, session.begin():
        level = (await session.execute(text("SHOW transaction_isolation"))).scalar_one()

    assert level == "read committed"


async def test_read_committed_overrides_a_repeatable_read_default(
    make_client: ClientFactory,
) -> None:
    """Every new connection defaults to REPEATABLE READ, as a changed server or role default
    would; application sessions must still run at READ COMMITTED."""
    app, _ = await make_client()
    engine = app.state.database.engine

    @event.listens_for(engine.sync_engine, "connect")
    def _default_to_repeatable_read(dbapi_connection, _record) -> None:  # type: ignore[no-untyped-def]
        autocommit = dbapi_connection.autocommit
        dbapi_connection.autocommit = True  # SET SESSION outside any transaction
        cursor = dbapi_connection.cursor()
        cursor.execute("SET SESSION default_transaction_isolation = 'repeatable read'")
        cursor.close()
        dbapi_connection.autocommit = autocommit

    async with app.state.database.session_factory() as session, session.begin():
        default = (await session.execute(text("SHOW default_transaction_isolation"))).scalar_one()
        level = (await session.execute(text("SHOW transaction_isolation"))).scalar_one()

    assert default == "repeatable read"  # the simulated default really applied
    assert level == "read committed"
