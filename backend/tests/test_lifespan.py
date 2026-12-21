"""Application lifespan: database resources are released on every shutdown path."""

from collections.abc import Callable

import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app


def _track_dispose(app: FastAPI) -> list[bool]:
    calls: list[bool] = []
    original = app.state.database.dispose

    async def recording_dispose() -> None:
        calls.append(True)
        await original()

    app.state.database.dispose = recording_dispose
    return calls


async def test_lifespan_disposes_database_on_normal_shutdown(
    make_settings: Callable[..., Settings],
) -> None:
    app = create_app(make_settings())
    calls = _track_dispose(app)

    async with app.router.lifespan_context(app):
        pass

    assert calls == [True]


async def test_lifespan_disposes_database_when_shutdown_exits_through_an_exception(
    make_settings: Callable[..., Settings],
) -> None:
    """Regression: an exception thrown into the lifespan at `yield` must not skip dispose."""
    app = create_app(make_settings())
    calls = _track_dispose(app)

    with pytest.raises(RuntimeError, match="server failed"):
        async with app.router.lifespan_context(app):
            raise RuntimeError("server failed while running")

    assert calls == [True]
