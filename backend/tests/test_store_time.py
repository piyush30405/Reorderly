"""Store-local calendar logic (ADR 0007 "Time")."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.shared.store_time import store_now, store_today, to_store_time

KOLKATA = ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        (datetime(2026, 12, 21, 18, 29, tzinfo=UTC), date(2026, 12, 21)),
        (datetime(2026, 12, 21, 18, 31, tzinfo=UTC), date(2026, 12, 22)),
    ],
)
def test_today_follows_the_store_day_boundary(instant: datetime, expected: date) -> None:
    assert store_today(KOLKATA, now=instant) == expected


def test_conversion_keeps_the_instant() -> None:
    instant = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    local = to_store_time(instant, KOLKATA)

    assert local == instant
    assert local.utcoffset() == timedelta(hours=5, minutes=30)
    assert (local.hour, local.minute) == (17, 30)


def test_defaults_to_the_current_time() -> None:
    before = datetime.now(UTC)

    assert before <= store_now(KOLKATA) <= datetime.now(UTC)


def test_naive_datetimes_are_rejected() -> None:
    naive = datetime(2026, 12, 21, 12, 0)

    for call in (
        lambda: to_store_time(naive, KOLKATA),
        lambda: store_now(KOLKATA, now=naive),
        lambda: store_today(KOLKATA, now=naive),
    ):
        with pytest.raises(ValueError, match="Naive"):
            call()
