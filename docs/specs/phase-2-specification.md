# Phase 2 specification: authentication and product catalogue

- **Status:** Draft for review. No Phase 2 application code is written until this
  specification is approved.
- **Date:** 2026-12-21
- **Branch:** `feature/phase-2-auth-catalogue`
- **Decisions:** [ADR 0006](../adr/0006-authentication-and-rbac.md) (authentication and
  roles), [ADR 0007](../adr/0007-store-timezone-and-currency.md) (timezone and currency),
  [ADR 0008](../adr/0008-units-and-quantities.md) (units and quantities). Each ADR
  separates the owner's accepted decisions (section A) from proposed implementation
  (section B); this document details section B.
- **Source requirements:** SRS FR-01, FR-02, NFR-01/02/06/07/08/09/12, sections 6.1, 6.2,
  6.9, 8, 11, 12, 15, 16 (Phase 2).

## 1. Scope

**In scope:** authentication (login, refresh, logout, current user), role-based access
control, user management, product catalogue (create, edit, deactivate, reactivate, list,
search, view), category management (create, edit warning windows), audit logging for all
of these, store timezone and currency settings, and the shared quantity validator.

**Out of scope (later phases):** inventory batches, receiving, POS, payments, FreshGuard
alerts, forecasting, agents, dashboard metrics, email delivery, password self-service
("forgot password"), unit conversion, tax rules.

## 2. Architecture

The Phase 1 modular monolith is unchanged (ADR 0001; decision A13 in ADR 0006). Phase 2
adds code to three existing placeholder modules and two shared helpers. Routes stay thin;
business rules live in services.

```
backend/app/
  core/
    config.py          + JWT, cookie, rate-limit, STORE_TIMEZONE, STORE_CURRENCY settings
    security.py        NEW  Argon2id hashing, JWT encode/decode, refresh-token generation
  shared/
    quantities.py      NEW  QuantityUnit, precision table, validate_quantity (ADR 0008)
    store_time.py      NEW  store_now(), store_today(), to_store_time() (ADR 0007)
    pagination.py      NEW  limit/offset parameters and Page[T] response schema
  modules/
    auth/              users, roles, tokens, login rate limiting, owner bootstrap CLI
      models.py        User, RefreshToken, LoginAttempt
      schemas.py       request/response models
      service.py       login, refresh (rotation + replay detection), logout, user management
      dependencies.py  get_current_user, require_roles(...)
      routes.py        /auth/*, /users/*
      cli.py           create-owner (idempotent, advisory-locked)
    audit/
      models.py        AuditLog
      service.py       record(...) (writes in the caller's transaction)
    products/
      models.py        ProductCategory, Product
      schemas.py
      service.py       catalogue rules: SKU uniqueness, unit precision, soft deactivation
      routes.py        /categories/*, /products/*
    settings/          NEW (small)  GET /settings/store
```

Dependency direction: `products` and `auth` call `audit.service`. `products` uses `auth`
only through `require_roles`. No module queries another module's tables.

## 3. Database migration plan

Two new revisions after `0001`. Every revision has a working `downgrade()`, and the
migration round-trip test covers both.

### Revision `0002_auth_and_audit`

```sql
CREATE TYPE user_role AS ENUM ('OWNER', 'INVENTORY_STAFF');   -- SRS 6.1: ENUM

CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  full_name     varchar(120) NOT NULL CHECK (length(btrim(full_name)) > 0),
  email         varchar(254) NOT NULL CHECK (email = lower(btrim(email))),
  password_hash text         NOT NULL,
  role          user_role    NOT NULL,
  is_active     boolean      NOT NULL DEFAULT true,
  created_at    timestamptz  NOT NULL DEFAULT now(),
  updated_at    timestamptz  NOT NULL DEFAULT now(),
  CONSTRAINT uq_users_email UNIQUE (email)
);

CREATE TABLE refresh_tokens (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid        NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  family_id    uuid        NOT NULL,
  token_hash   char(64)    NOT NULL,          -- SHA-256 hex; raw token never stored
  expires_at   timestamptz NOT NULL,          -- absolute: inherited from the login
  used_at      timestamptz NULL,              -- set when rotated
  revoked_at   timestamptz NULL,              -- set on logout / replay / deactivation
  created_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_refresh_tokens_token_hash UNIQUE (token_hash)
);
CREATE INDEX ix_refresh_tokens_user_id   ON refresh_tokens (user_id);
CREATE INDEX ix_refresh_tokens_family_id ON refresh_tokens (family_id);

CREATE TABLE login_attempts (                 -- failed attempts only
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email        varchar(254) NOT NULL,         -- normalised
  ip_address   inet         NOT NULL,
  attempted_at timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX ix_login_attempts_email_ip_time ON login_attempts (email, ip_address, attempted_at);

CREATE TABLE audit_logs (                     -- SRS 6.9
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id     uuid         NULL REFERENCES users(id) ON DELETE RESTRICT,  -- actor
  action      varchar(64)  NOT NULL,
  entity_type varchar(64)  NOT NULL,
  entity_id   uuid         NULL,              -- NULL e.g. for a failed login with unknown email
  old_values  jsonb        NULL,
  new_values  jsonb        NULL,
  reason      text         NULL,
  created_at  timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX ix_audit_logs_entity     ON audit_logs (entity_type, entity_id);
CREATE INDEX ix_audit_logs_user_time  ON audit_logs (user_id, created_at);
CREATE INDEX ix_audit_logs_created_at ON audit_logs (created_at);
```

Downgrade: drop `audit_logs`, `login_attempts`, `refresh_tokens`, `users`, then the
`user_role` type.

### Revision `0003_product_catalogue`

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;       -- trusted extension (PostgreSQL 13+)

CREATE TABLE product_categories (            -- SRS 6.2
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name                varchar(80) NOT NULL CHECK (length(btrim(name)) > 0),
  expiry_warning_days integer     NOT NULL CHECK (expiry_warning_days BETWEEN 0 AND 365),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_product_categories_name_ci ON product_categories (lower(name));

INSERT INTO product_categories (name, expiry_warning_days) VALUES   -- SRS FR-07 defaults
  ('Dairy', 2), ('Bakery', 1), ('Fruits and vegetables', 2),
  ('Packaged food', 7), ('Frozen food', 14), ('Other', 7);

CREATE TABLE products (                       -- SRS 6.2
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  category_id   uuid          NOT NULL REFERENCES product_categories(id) ON DELETE RESTRICT,
  sku           varchar(64)   NOT NULL,
  name          varchar(200)  NOT NULL CHECK (length(btrim(name)) > 0),
  description   text          NULL,
  unit          varchar(16)   NOT NULL
                CHECK (unit IN ('PIECE','PACK','BOX','DOZEN','KG','GRAM','LITRE','ML')),
  selling_price numeric(12,2) NOT NULL CHECK (selling_price >= 0),
  cost_price    numeric(12,2) NOT NULL CHECK (cost_price >= 0),
  reorder_level numeric(12,3) NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
  is_active     boolean       NOT NULL DEFAULT true,
  created_at    timestamptz   NOT NULL DEFAULT now(),
  updated_at    timestamptz   NOT NULL DEFAULT now(),
  CONSTRAINT uq_products_sku UNIQUE (sku),
  CONSTRAINT ck_products_reorder_level_unit_precision
    CHECK (unit IN ('KG','LITRE') OR reorder_level = trunc(reorder_level))
);
CREATE INDEX ix_products_name        ON products (name);           -- SRS 8.2
CREATE INDEX ix_products_category_id ON products (category_id);    -- SRS 8.2
CREATE INDEX ix_products_name_trgm   ON products USING gin (name gin_trgm_ops);
CREATE INDEX ix_products_sku_trgm    ON products USING gin (sku gin_trgm_ops);
```

Downgrade: drop `products` and `product_categories`. The `pg_trgm` extension is left
installed: it may predate this revision, and dropping a shared extension could break
other objects. It contains no data.

### Deviations from the SRS tables, all additive

| Change | Reason |
|---|---|
| `refresh_tokens`, `login_attempts` tables | ADR 0006 B: rotation and revocation, and rate limiting without Redis. |
| `product_categories.updated_at` | Consistency with other mutable tables; edits are also audited. |
| `audit_logs.entity_id` nullable | A failed login with an unknown email has no entity. |
| Case-insensitive unique category names | Prevents "Dairy" and "dairy" coexisting. |
| `products.reorder_level` default 0 | A new product may have no reorder threshold yet. |

### Test-database isolation (completes ADR 0004's Phase 1 note)

With business tables present, tests need isolation. After each test, an autouse fixture
truncates `audit_logs`, `login_attempts`, `refresh_tokens`, `products`, `users` and
`product_categories`, then restores the category rows from a snapshot taken right after
the session migrated to head. The migration's seed data is therefore the single source,
with no duplicate copy in the tests. The Phase 1 test asserting "no business tables" is
replaced by one asserting the exact expected table set at head.

## 4. API contract (all under `/api/v1`)

Errors use the Phase 1 envelope (ADR 0005). Money and quantities are JSON strings (ADR 0008).

| Method & path | Roles | Purpose | Success | Notable errors |
|---|---|---|---|---|
| `POST /auth/login` | public | Email + password → access token; sets refresh cookie | 200 | 401 `invalid_credentials`, 429 `rate_limited` |
| `POST /auth/refresh` | refresh cookie | Rotate refresh token → new access token | 200 | 401 `invalid_refresh_token`, 403 `origin_not_allowed` |
| `POST /auth/logout` | refresh cookie | Revoke token family, clear cookie | 204 | 403 `origin_not_allowed` |
| `GET /auth/me` | any | Current user | 200 | 401 |
| `GET /users` | OWNER | List users (paginated, filter `role`, `is_active`) | 200 | 401, 403 |
| `POST /users` | OWNER | Create user | 201 | 409 `email_conflict`, 422 |
| `GET /users/{id}` | OWNER | User details | 200 | 404 |
| `PATCH /users/{id}` | OWNER | Change `full_name`, `role`, `is_active` | 200 | 409 `last_owner`, 422 |
| `POST /users/{id}/reset-password` | OWNER | Set a new password; revokes sessions | 204 | 422 |
| `GET /categories` | any | List categories | 200 | 401 |
| `POST /categories` | OWNER | Create category | 201 | 409 `category_name_conflict` |
| `PATCH /categories/{id}` | OWNER | Rename / change `expiry_warning_days` | 200 | 409, 422 |
| `GET /products` | any | Paginated list; filters `category_id`, `status=active\|inactive\|all` (default `active`) | 200 | 401 |
| `GET /products/search?q=` | any | Name contains `q` or SKU starts with `q` (case-insensitive), active only by default; ranked: exact SKU, SKU prefix, name | 200 | 422 (empty `q`) |
| `GET /products/{id}` | any | Product details | 200 | 404 |
| `POST /products` | OWNER | Create product | 201 | 409 `sku_conflict`, 422 `invalid_quantity` |
| `PATCH /products/{id}` | OWNER | Edit fields (not `is_active`) | 200 | 409, 422 |
| `POST /products/{id}/deactivate` | OWNER | Soft-deactivate | 200 | 404 |
| `POST /products/{id}/reactivate` | OWNER | Reactivate | 200 | 404 |
| `GET /settings/store` | any | `{timezone, currency, locale}` | 200 | 401 |

Authentication failures: 401 `unauthorized` (missing, malformed or invalid token) or
401 `token_expired`; wrong role: 403 `forbidden`. Pagination: `limit` (default 25,
maximum 100) and `offset`; responses are `{items, total, limit, offset}`. Search escapes
`%` and `_` in `q`. There are no `DELETE` endpoints for users, categories or products (A12).

**Field rules (proposed):**
- **SKU:** trimmed and upper-cased, 1–64 characters from `A–Z 0–9 . _ -`; unique.
- **Product name:** 1–200 characters. **Category name:** 1–80, unique ignoring case.
- **Prices:** ≥ 0 with at most 2 decimal places. More decimals are rejected, never rounded
  (the same silent-rounding risk as quantities).
- **`reorder_level`:** validated by `validate_quantity(..., allow_zero=True)` against the
  product's unit. A unit change revalidates the existing `reorder_level`.
- **Warning days:** an integer from 0 to 365.

## 5. Configuration (new environment variables)

| Variable | Default | Notes |
|---|---|---|
| `JWT_SECRET_KEY` | none | Required in `test` and `production`; in `development` a random key is generated per process if unset (ADR 0006). |
| `JWT_ACCESS_TOKEN_TTL_SECONDS` | `900` | 15 minutes |
| `REFRESH_TOKEN_TTL_DAYS` | `7` | Absolute session lifetime |
| `REFRESH_COOKIE_SECURE` | `true` | Kept `true`; localhost is a secure context |
| `LOGIN_MAX_FAILED_ATTEMPTS` | `5` | Per email + IP |
| `LOGIN_ATTEMPT_WINDOW_SECONDS` | `900` | 15 minutes |
| `STORE_TIMEZONE` | `Asia/Kolkata` | Validated with `zoneinfo` |
| `STORE_CURRENCY` | `INR` | Only `INR` accepted for now |

The client IP for rate limiting is the direct peer address. Uvicorn's proxy-header
support stays off, so a client cannot spoof its IP with `X-Forwarded-For`.

## 6. Frontend

- **Auth state (`features/auth`):**
  - the access token lives in a memory-only store;
  - `AuthProvider` tries `/auth/refresh` on start, then exposes `user`, `status`, `login`
    and `logout`;
  - `apiRequest` adds the bearer token and, on a 401, makes **one** shared refresh
    attempt and retries once. If the refresh fails, the user is signed out and sent to
    `/login`.
- **Routing:**
  - `/login` is public; everything else is behind `RequireAuth`;
  - owner-only routes (Settings) are also behind `RequireRole("OWNER")`;
  - navigation items declare their roles, and items hidden from a role are also
    unreachable by URL.
- **Products page:**
  - a table with debounced search, a status filter and pagination;
  - owners get create/edit dialogs (unit selector, precision hints that mirror ADR 0008
    while the backend stays authoritative) and deactivate/reactivate with confirmation;
  - staff see the same data with no edit controls.
- **Settings page (owner only):**
  - **Users:** list, create, edit role and status, reset password;
  - **Categories:** create, rename, edit warning days;
  - **Store:** timezone and currency, read-only.
- **Formatting (`lib/format.ts`):**
  - money with `Intl.NumberFormat("en-IN", {currency: "INR"})`;
  - dates with `Intl.DateTimeFormat("en-IN", {timeZone})` using the store timezone
    from `/settings/store`;
  - quantities with the unit's precision.

  The Phase 1 status card switches to the store timezone.
- **New dependencies:** the shadcn/ui components Button, Input, Label, Select, Dialog,
  AlertDialog and Table, which bring their Radix UI packages. No form library: forms are
  controlled components that display the backend's field errors.

## 7. Tests

**Backend (pytest, real PostgreSQL):**
- **Passwords:** Argon2id hash and verify, rehash on login when parameters change, length
  limits.
- **Login:** success; one generic failure for unknown email, wrong password and inactive
  user; rate limit triggers on the 6th failure within the window and resets after a
  success; audit events written.
- **Tokens:** expired, tampered, wrong type, wrong audience and missing tokens → 401;
  deactivation and role changes take effect on the next request (A8).
- **Refresh:**
  - rotation issues a new token and the old one stops working;
  - replaying a used token revokes the whole family (A9);
  - concurrent refresh with the same token → exactly one success;
  - the absolute lifetime is not extended by rotation;
  - a wrong or missing `Origin` → 403.
- **Logout:** revokes the family and is idempotent.
- **Owner bootstrap (A10):** creates the first owner; a second run is a no-op with exit
  code 0 that leaves the existing password unchanged; two concurrent runs create exactly
  one owner; it never accepts the password as an argument.
- **User management:** owner-only; email conflict; the last-owner and self-demotion
  protections; password reset revokes sessions.
- **Permission matrix:** every route tested against anonymous, staff and owner callers.
- **Quantities (ADR 0008):** every unit at its precision boundary (`1.5 PIECE` rejected,
  `0.750 KG` accepted, `1.2345 KG` rejected, `2.000 PIECE` accepted), negative values,
  the range limit, and the database CHECK backstop.
- **Catalogue:**
  - SKU normalisation and conflict; price precision;
  - seeded categories match the SRS defaults;
  - search ranking and wildcard escaping;
  - pagination;
  - soft deactivation (no deletes) and hiding inactive products by default;
  - audit entries for every change, recording only the changed fields.
- **Store time (ADR 0007):** `store_today()` across the IST midnight boundary (for
  example 2026-12-21T18:29Z is 23:59 IST on 21 December; 18:31Z is already 22 December).
- **Migrations:** 0001 → 0003 → base round trip, and the exact table set at head.

**Frontend (Vitest + React Testing Library):**
- **Login:** form, error display and rate-limit message.
- **Auth flow:** refresh on start, a 401 triggering one refresh and a retry, sign-out
  when the refresh fails, the token never written to storage.
- **Access:** route guards, and navigation and pages by role.
- **Products:** list, search and pagination; owner create/edit, including backend
  validation errors and the precision hint; staff read-only view.
- **Settings:** the Users, Categories and Store sections.
- **Formatters:** INR and IST.

**End-to-end (proposed, optional for Phase 2):** a first Playwright smoke test (log in
as owner → create a product → find it by search → log in as staff and confirm read-only
access). ADR 0004 schedules Playwright for Phase 4 at the latest; Phase 2 is the first
phase with a real user flow to test.

## 8. Implementation order (small, reviewable commits)

1. Documentation: ADRs 0006–0008 and this specification.
2. Shared foundations: settings additions, `quantities.py`, `store_time.py`,
   `pagination.py`, `security.py`, with unit tests.
3. Migration `0002` + `auth` and `audit` modules + owner CLI + tests.
4. Migration `0003` + `products`/`categories` + `settings` modules + tests.
5. Frontend auth: token store, provider, guards, login page, `apiRequest` integration.
6. Frontend Products and Settings pages, formatters, status card timezone.
7. README/AGENTS/`.env.example` updates; full validation; pull request.

Every commit keeps the application working and its tests passing.

## 9. Acceptance criteria

1. Both roles can log in; wrong credentials, inactive users and rate limiting behave as
   specified, with no user enumeration.
2. Every protected route returns 401 to anonymous callers and 403 to the wrong role,
   matching the ADR 0006 permission matrix (proven by tests).
3. Refresh rotation and replay detection work, including under concurrency; logout
   revokes the session.
4. Owner bootstrap is idempotent and concurrency-safe, with no default credentials.
5. Owners manage users; the store can never lose its last active owner.
6. Owners create, edit, deactivate and reactivate products. Staff have read-only access.
   No product is ever deleted.
7. Categories are seeded with the SRS defaults; only owners create them and edit
   warning windows.
8. Search by name and SKU works and is case-insensitive.
9. Quantities follow ADR 0008 exactly; values are never silently rounded.
10. Authentication, user management and catalogue changes are audited in the same
    transaction.
11. Times display in Asia/Kolkata and money in ₹ with Indian digit grouping.
12. All backend and frontend tests, lint, type checks and the production build pass;
    Docker Compose starts healthy; CLAUDE.md and `docs/SRS.md` are unchanged.
