"""Store-local time (docs/adr/0007).

Instants are stored in UTC; "today" and business-day logic use the store's zone, never the
server's. Pure functions: callers pass the zone (``settings.store_zone``).
"""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def to_store_time(value: datetime, zone: ZoneInfo) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Naive datetimes are not accepted: stored instants are UTC-aware")
    return value.astimezone(zone)


def store_now(zone: ZoneInfo, *, now: datetime | None = None) -> datetime:
    return to_store_time(datetime.now(UTC) if now is None else now, zone)


def store_today(zone: ZoneInfo, *, now: datetime | None = None) -> date:
    return store_now(zone, now=now).date()
