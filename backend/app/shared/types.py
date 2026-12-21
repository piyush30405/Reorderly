"""Shared column types.

Money and inventory quantities are always NUMERIC, never floating point (NFR-07, NFR-08).
"""

from sqlalchemy import Numeric

# NUMERIC(12,2): selling price, cost price, totals.
Money = Numeric(12, 2, asdecimal=True)

# NUMERIC(12,3): fractional quantities such as 0.750 kg.
Quantity = Numeric(12, 3, asdecimal=True)
