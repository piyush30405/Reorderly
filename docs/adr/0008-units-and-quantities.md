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

As defence in depth, each table storing a quantity gets a CHECK constraint that
whole-number units hold whole values. On `products` (Phase 2) this applies to
`reorder_level`:

```sql
CHECK (unit IN ('KG', 'LITRE') OR reorder_level = trunc(reorder_level))
```

and `products.unit` is limited to the eight units by a CHECK constraint, not a PostgreSQL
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
