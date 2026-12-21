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

- **Storage:** `NUMERIC(12,2)` in rupees with paise (already in `app/shared/types.py`).
  The maximum, ₹9,999,999,999.99, is far above any single-store amount.
- **Arithmetic:** Python `Decimal` only, never `float`. Results are rounded to paise with
  `ROUND_HALF_UP`, the conventional commercial rounding, at the point an amount is stored.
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
