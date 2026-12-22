"""Guards for test isolation (Phase 2 specification, section 11)."""

import pytest

from tests import conftest


def test_refuses_to_run_under_xdist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")

    with pytest.raises(pytest.exit.Exception, match="xdist"):
        conftest.pytest_configure(None)  # type: ignore[arg-type]
