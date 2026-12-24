# ADR 0007: Store timezone and currency

- **Status:** Section A accepted by the project owner (2026-12-21). Section B is the
  *proposed* implementation, pending review of the Phase 2 specification
  ([docs/specs/phase-2-specification.md](../specs/phase-2-specification.md)).
- **Date:** 2026-12-21
- **Phase:** 2 (applies to all later phases)

## Context

NFR-06 requires all timestamps to be stored in UTC and displayed in the store's local
timezone. NFR-07 requires decimal types for money. The SRS names neither the store's
timezone nor its currency, and the Phase 1 review flagged both as open.

## A. Decisions (accepted by the project owner)

| # | Decision | Rationale |
|---|---|---|
| A1 | **Store timezone: `Asia/Kolkata` (IST, UTC+05:30).** | The simulated store operates in India. |
| A2 | **Currency: Indian Rupee, `INR` (₹).** | Same reason; matches the simulated UPI payment method in the SRS. |

## B. Implementation details (proposed for the Phase 2 plan)

### Time

- **Storage stays UTC** (`TIMESTAMPTZ`, NFR-06). The timezone affects only display and
  calendar logic, never stored instants.
- **Configuration:** `STORE_TIMEZONE=Asia/Kolkata`, validated at startup as an IANA zone
  name through `zoneinfo`. It is not a fixed `+05:30` offset, so the code stays correct if
  the zone changes and works for other stores.
- **Store-local calendar logic** uses this zone, not the server or browser zone. This
  covers "today", business-day boundaries for daily, weekly and monthly sales (Phase 8),
  and comparing a batch's `expiry_date` (a `DATE`) with today when deciding whether
  stock is expired or near expiry (Phases 3–5). A batch expiring "today" is judged against
  the date in Kolkata, not in UTC.
- **API:** timestamps are returned as ISO 8601 in UTC; the store timezone is published by
  a settings endpoint so the frontend formats with it.
- **Frontend display:** `Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata" })`
  rather than the browser's own zone, so every user sees store time. This also resolves
  the Phase 1 status card, which currently uses the browser zone.

### Money

- **Storage:** amounts in rupees with paise (2 decimal places). The maximum,
  ₹9,999,999,999.99, is far above any single-store amount.
- **User-entered prices are never rounded:** a price with more than 2 decimal places is
  rejected with 422 by the backend validator, before it reaches the database.
- **Arithmetic:** Python `Decimal` only, never `float`. Amounts the system **calculates**
  (for example line totals in Phase 4) are rounded to paise with `ROUND_HALF_UP`, the
  conventional commercial rounding. That rounding is explicit, in the service, before
  storage.

### Database-level price precision: the `money_amount` domain

*Approved in principle by the project owner on 2026-12-21; remains a proposed
implementation detail until the final specification review.*

**Why a domain is needed.** PostgreSQL cannot protect a `NUMERIC(12,2)` column against
extra precision. The value is converted to the column type **before** any CHECK constraint
runs, so the constraint only ever sees the rounded value. Verified on PostgreSQL 17.12:
`NUMERIC(12,2)` with `CHECK (price = round(price, 2))` stored `1.005` as `1.01` and `2.344`
as `2.34` without error.

**Definition** (created by explicit DDL in migration `0003`):

```sql
CREATE DOMAIN money_amount AS numeric
  CONSTRAINT money_amount_finite
    CHECK (VALUE NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
  CONSTRAINT money_amount_two_decimals
    CHECK (VALUE = round(VALUE, 2))
  CONSTRAINT money_amount_range
    CHECK (VALUE BETWEEN -9999999999.99 AND 9999999999.99);
```

**How it meets each requirement:**

| Requirement | How it is met | Verified (PostgreSQL 17.12) |
|---|---|---|
| At most two meaningful decimal places | `money_amount_two_decimals`. Trailing zeros are not meaningful, so `12.500` equals `round(12.500, 2)` and is accepted | `12.5`, `12.50`, `12.500` accepted |
| Reject excessive precision, never round | Unscaled `numeric` keeps the input exactly; the check rejects it | `1.005` rejected |
| Same range as `NUMERIC(12,2)` | `money_amount_range`: ±9,999,999,999.99 | `9999999999.99` accepted; `10000000000` rejected |
| Reject NaN and infinity | `money_amount_finite`, explicit and named. The range check would also reject them, but only incidentally | `NaN`, `Infinity`, `-Infinity` rejected |
| Reject negatives where the field must be non-negative | A **column** CHECK `>= 0` on each non-negative field. The domain itself allows negatives, for future signed amounts such as refunds | `-1.00` rejected by the column check |
| NULL | Domains allow NULL; columns declare `NOT NULL` where required | `NULL` rejected by `NOT NULL` |

**Layers:**
1. **Backend validation comes first.** `validate_price` rejects non-finite, negative and
   over-precise values with a clear 422 `invalid_price` before any SQL runs, then
   quantises accepted values to 2 places, so stored values have a consistent scale of 2.
2. **The domain is the backstop** for anything that bypasses the service layer (scripts,
   future code paths, manual SQL). If a domain or column check is violated anyway, the
   service maps the `IntegrityError` for the `money_amount_*` and price `>= 0` constraints
   to 422 `invalid_price`, never a 500.

**SQLAlchemy and Alembic compatibility (verified with SQLAlchemy 2.0.59 and Alembic 1.20.1):**
- **Model type:** models declare money columns as
  `postgresql.DOMAIN("money_amount", Numeric(asdecimal=True), create_type=False)` (the
  shared `Money` type in `app/shared/types.py`). With `create_type=False`, SQLAlchemy never
  emits its own `CREATE DOMAIN`; the migration's named-constraint DDL is the only definition.
- **Round trip:** the ORM wrote and read `Decimal("45.00")` through this type, getting back a
  `Decimal`; Core round-trips `12.50` and `0` as `Decimal`. Violations surface as
  `IntegrityError` wrapping psycopg's `CheckViolation` and naming the constraint.
- **Autogenerate:** PostgreSQL reflects the column as `DOMAIN('money_amount', NUMERIC())`.
  - with the `DOMAIN` model type, Alembic autogenerate (`compare_type=True`) reports
    **no differences**;
  - with plain `Numeric` or `Numeric(12,2)` it reports a false `modify_type` on every run.

  The `DOMAIN` model type is therefore required.
- **Migrations:** `0003` creates the domain with `op.execute` before the tables that use
  it; its downgrade drops it after them.

**Columns:** `products.selling_price` and `products.cost_price` are `money_amount NOT NULL`
with a column CHECK `>= 0`. Later money columns (sales, payments, returns) reuse the domain.

**Explicit technical deviation from SRS section 6.2.** The SRS specifies `NUMERIC(12,2)` for
`selling_price` and `cost_price` (and for money in other tables). This design declares
those columns as the `money_amount` domain over unscaled `numeric`. Precision (2 decimal
places) and range (±9,999,999,999.99) are unchanged; what changes is that over-precise
input is **rejected instead of silently rounded**. The SRS itself is not modified. The
deviation is recorded here, in the specification's deviation table and in the migration's
docstring.
- **Configuration:** `STORE_CURRENCY=INR` (ISO 4217). Currency is fixed per deployment:
  stored amounts carry no currency code, so changing it later would reinterpret existing
  data. Validation accepts only `INR` until multi-currency is a requirement.
- **Frontend display:** `Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" })`
  renders the ₹ sign and Indian digit grouping (for example ₹1,23,456.78).
- **Tax (GST)** is out of scope for Phase 2. The SRS has `tax_amount` columns but no tax
  rules, so sales will record a tax of 0 until tax rules are specified.

## Consequences

- Every later phase that reasons about dates ("expired", "today's sales") must use the
  store timezone helper, not `date.today()` or the database server's `CURRENT_DATE`;
  tests will cover the IST/UTC day boundary.
- Display formatting is centralised in shared frontend helpers, so the currency and zone
  are not hardcoded across components.
