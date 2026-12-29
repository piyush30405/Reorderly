"""Shared column types.

Money and inventory quantities are always exact decimals, never floating point (NFR-07,
NFR-08).
"""

from sqlalchemy import Numeric
from sqlalchemy.dialects.postgresql import DOMAIN

# The money_amount domain (docs/adr/0007; Phase 2 specification 3.2): unscaled numeric that
# rejects NaN, +/-Infinity, more than 2 decimal places and values beyond +/-9,999,999,999.99,
# instead of rounding them as NUMERIC(12,2) would. Migration 0003 creates it with named
# constraints; create_type=False keeps SQLAlchemy from emitting a second CREATE DOMAIN.
# Declaring the domain (not plain Numeric) is also what keeps Alembic's drift check clean.
Money = DOMAIN("money_amount", Numeric(asdecimal=True), create_type=False)

# NUMERIC(12,3): fractional quantities such as 0.750 kg (docs/adr/0008 A3).
Quantity = Numeric(12, 3, asdecimal=True)
