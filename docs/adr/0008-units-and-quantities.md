# ADR 0008: Units of measure and quantity precision

- **Status:** Section A accepted by the project owner (2026-12-21). Section B is the
  *proposed* implementation, pending review of the Phase 2 specification
  ([docs/specs/phase-2-specification.md](../specs/phase-2-specification.md)).
- **Date:** 2026-12-21
- **Phase:** 2 (binding for Phases 3–5: inventory, receiving, POS and returns)

## Context

FR-02 requires support for "pieces, kilograms, litres, and other quantity units", and
NFR-08 requires fractional quantities. SRS section 6.2 stores `products.unit` as a
`VARCHAR` and quantities as `NUMERIC(12,3)`, but does not define the list of units or
which units may be fractional.

## A. Decisions (accepted by the project owner)

| # | Decision | Rationale |
|---|---|---|
| A1 | **A fixed set of units: `PIECE`, `PACK`, `BOX`, `DOZEN`, `KG`, `GRAM`, `LITRE`, `ML`.** | Covers a supermarket's countable, weighed and liquid goods; a closed list avoids free-text variants such as "kg", "Kg" and "kilo". |
| A2 | **Precision by unit:** `PIECE`, `PACK`, `BOX`, `DOZEN`, `GRAM` and `ML` accept **whole numbers only**; `KG` and `LITRE` accept **up to 3 decimal places**. | Weighed and liquid goods are sold in fractions down to a gram or millilitre; countable goods and the small units are not split. |
| A3 | **Quantities are stored as PostgreSQL `NUMERIC(12,3)`.** | Exact decimal storage (NFR-08), matching SRS section 6. |
| A4 | **Unit-specific precision is validated in the backend.** | CLAUDE.md: business rules are never enforced only in the frontend. |
| A5 | **The unit of every inventory batch (and every quantity recorded against a product) must match the product's unit.** | A quantity is meaningless without its unit; mixing units would corrupt stock levels. |
| A6 | **No automatic unit conversion in Phase 2.** | Conversion (for example 1 `DOZEN` = 12 `PIECE`) is a separate feature with its own rules and is not required. |
| A7 | **The same quantity validation applies in every future module that accepts quantities** (inventory, receiving, POS, returns, adjustments). | One rule, enforced in one place, keeps stock arithmetic consistent across the system. |

## B. Implementation (proposed)

### One shared validator

`app/shared/quantities.py` is the single source of truth, and every module uses it (A7):

- `QuantityUnit` is a string enum of the eight units, with a precision table:
  `KG` and `LITRE` allow 3 decimal places; every other unit allows 0.
- `validate_quantity(value: Decimal, unit: QuantityUnit, *, allow_zero: bool) -> Decimal`
  rejects any value that is not finite, is negative (or zero, unless allowed), has more
  decimal places than the unit permits, or exceeds the `NUMERIC(12,3)` range
  (999,999,999.999). Failures raise an `AppError` with code `invalid_quantity`, which
  returns 422 with the field name, unit and rule in `details`.
- Trailing zeros are not counted as decimal places: `2.000` is a valid `PIECE` quantity
  and normalises to `2`.

### Why validation must happen before the database

PostgreSQL **does not reject** extra decimal places in `NUMERIC(12,3)`; it rounds them
silently, so `1.2345` is stored as `1.235` (verified on PostgreSQL 17.12). Relying on the
column type would therefore change user-entered quantities without any error. The backend
validator rejects such values **before** they reach the database.

The database cannot add this protection while the column is `NUMERIC(12,3)`: the value is
converted to the column type before any CHECK constraint runs. ADR 0007 proposes a domain
over unscaled `numeric` for prices. The same technique for quantities would replace the
`NUMERIC(12,3)` type that decision A3 fixes, so it is **not** proposed here. The backend
validator is the guard against silent rounding of quantities. The CHECK backstop below
still catches fractional values in whole-number units, because those survive the
conversion to 3 decimal places (for example `1.5` in `PIECE`).

### Database backstop

As defence in depth, each table storing a quantity gets named CHECK constraints. On
`products` (Phase 2) they apply to `reorder_level`:

```sql
  reorder_level numeric(12,3) NOT NULL DEFAULT 0
                CONSTRAINT ck_products_reorder_level_not_nan
                  CHECK (reorder_level <> 'NaN'::numeric)
                CONSTRAINT ck_products_reorder_level_non_negative
                  CHECK (reorder_level >= 0),
  CONSTRAINT ck_products_reorder_level_unit_precision
    CHECK (unit IN ('KG','LITRE') OR reorder_level = trunc(reorder_level))
```

**Why NaN needs its own constraint.** PostgreSQL can store `NaN` in a `NUMERIC(12,3)` column. It
sorts `NaN` above every number and treats it as equal to itself, so `NaN >= 0` and
`NaN = trunc(NaN)` are both **true**, and `NaN` passes the other two constraints. Verified on
PostgreSQL 17.12:

| Value | Result |
|---|---|
| `NaN` with only the other two constraints | **stored** |
| `NaN` with `ck_products_reorder_level_not_nan` (`PIECE` and `KG`) | rejected by that constraint |
| `Infinity` | rejected by the `NUMERIC(12,3)` type itself (`numeric field overflow`) |
| `-1` in `KG`; `1.5` in `PIECE` | rejected by the non-negative and unit-precision constraints |
| `0.750 KG`, `2.000 PIECE`, `0 ML`, `999999999.999 KG` | accepted |

The column type stays `NUMERIC(12,3)`, so decision A3 is unchanged. Quantity columns added in
later phases get the same `NaN` constraint.

### Numeric edge cases never become a 500

**At the API.** Verified with the project's FastAPI and Pydantic versions and error handlers:

| Input | Result |
|---|---|
| `NaN`, `Infinity`, `-Infinity`, as JSON numbers or strings; the number `1e400` | 422 `validation_error`: Pydantic's `Decimal` accepts only finite values |
| The **string** `"1e400"` or `"1E+999999"` | Accepted by Pydantic as a finite `Decimal`. A validator that quantises first then raises `decimal.InvalidOperation`, which became **HTTP 500** |

So `validate_quantity`, and `validate_price` in the same way, check in this order and never
quantise before the range is known: finite, not negative, within range, decimal places, and only
then quantise. They still check for non-finite values themselves, for callers other than the API.

**At the database**, if a value gets past the validators:

| Value in `reorder_level` | PostgreSQL error | Response |
|---|---|---|
| `NaN`, a negative, or a fraction in a whole-number unit | 23514, naming the `ck_products_reorder_level_*` constraint | 422 `invalid_quantity` |
| `Infinity`, `-Infinity`, or 1,000,000,000 and above | **22003** numeric overflow, with **no constraint name** | 422 `invalid_quantity` |

- SQLAlchemy raises 23514 as `IntegrityError` and 22003 as `DataError`, so the service handles
  both. Handling only constraint violations would turn an overflow into a 500.
- In `products`, only `reorder_level` can raise 22003: the price domain is unscaled and reports
  every violation by constraint name.
- An error matching none of the known constraints is still a 500, because it is a bug that should
  be seen, not hidden.

`products.unit` is limited to the eight units by a CHECK constraint, not a PostgreSQL
`ENUM` type, so adding a unit later is a simple constraint change in a migration.

### Units of batches and other records (A5, A6)

- Batches, receipt lines, sale lines and return lines do **not** store their own unit
  (none of those tables has a unit column in the SRS); every quantity is expressed in its
  product's unit. Any API payload that includes a unit must equal the product's unit, or
  the request is rejected with 422 `unit_mismatch`.
- From Phase 3, a product's unit cannot be changed once any batch or inventory movement
  references it; the request is rejected with 409 `unit_locked`. In Phase 2 no inventory
  exists, so the unit stays editable.

### Transport format

Quantities and money are serialised in API responses as **JSON strings** (`"0.750"`,
`"45.00"`) so no client parses them as floating point. Requests accept strings (preferred)
or JSON numbers, which are converted to `Decimal` from their textual form and then
validated.

## Consequences

- Phases 3–5 must call `validate_quantity` for every quantity they accept, and tests in
  each phase must cover the unit rules.
- Adding a unit later means updating the enum, the precision table and one CHECK
  constraint, in a migration.
