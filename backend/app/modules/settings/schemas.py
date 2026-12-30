"""Store settings response (Phase 2 specification section 8; ADR 0007)."""

from typing import Literal

from pydantic import BaseModel


class StoreSettings(BaseModel):
    """How the frontend formats times and money. Deployment configuration, not editable."""

    timezone: str  # an IANA name such as "Asia/Kolkata" (STORE_TIMEZONE)
    currency: Literal["INR"]  # STORE_CURRENCY; only INR is accepted (ADR 0007 A2)
    locale: Literal["en-IN"]  # ADR 0007's display locale; fixed, not configurable
