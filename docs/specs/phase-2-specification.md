# Phase 2 specification: authentication and product catalogue

- **Status:** Final specification for review (revision 3). Revision 2 was approved with two
  decisions (the `money_amount` domain and operator password recovery), which are
  incorporated here as proposed implementation details. No Phase 2 application code is
  written until this final review is complete.
- **Date:** 2026-12-21
- **Branch:** `feature/phase-2-auth-catalogue`
- **Decisions:** [ADR 0006](../adr/0006-authentication-and-rbac.md) (authentication and
  roles), [ADR 0007](../adr/0007-store-timezone-and-currency.md) (timezone and currency),
  [ADR 0008](../adr/0008-units-and-quantities.md) (units and quantities). Each ADR
  separates the owner's accepted decisions (section A) from proposed implementation
  (section B); this document details section B.
- **Source requirements:** SRS FR-01, FR-02, NFR-01/02/06/07/08/09/12, sections 6.1, 6.2,
  6.9, 8, 11, 12, 15, 16 (Phase 2).

### Revision 2 changes (review findings)

| # | Finding | Resolved in |
|---|---|---|
| 1 | Refresh-token concurrency | §5.1; ADR 0006 "Refresh: transaction and locking" |
| 2 | Lost refresh response | §5.2; ADR 0006 "Lost refresh response" |
| 3 | Logout cookie behaviour | §5.3; ADR 0006 "Logout" |
| 4 | Owner bootstrap and first login | §6; ADR 0006 "Owner bootstrap and first login" |
| 5 | Settings permissions | §8; ADR 0006 "Permission matrix" |
| 6 | Product state transitions | §7 |
| 7 | Test isolation | §11 |
| 8 | Price precision at database level | §3.2; ADR 0007 "Database-level price precision" |
| 9 | `pg_trgm` availability and failures | §3.3 |

### Revision 3 changes (owner decisions on revision 2)

| Decision | Resolved in |
|---|---|
| `money_amount` domain approved: two meaningful decimals, `NUMERIC(12,2)` range, NaN/±Infinity rejected, negatives rejected where non-negative, no rounding, backend validation first, SQLAlchemy/Alembic compatibility verified, documented as an explicit SRS 6.2 deviation | §3.2, §3.4, §4; ADR 0007 "Database-level price precision" |
| Operator `reset-password` approved with safeguards | §6.1; ADR 0006 "Operator password recovery" |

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
    types.py           Money becomes the money_amount DOMAIN type (create_type=False)
    quantities.py      NEW  QuantityUnit, precision table, validate_quantity (ADR 0008)
    money.py           NEW  validate_price: ≥ 0, ≤ 2 decimal places, quantise (ADR 0007)
    store_time.py      NEW  store_now(), store_today(), to_store_time() (ADR 0007)
    pagination.py      NEW  limit/offset parameters and Page[T] response schema
  modules/
    auth/              users, sessions, tokens, login rate limiting, owner bootstrap CLI
      models.py        User, RefreshTokenFamily, RefreshToken, LoginAttempt
      schemas.py       request/response models
      service.py       login, refresh (locking, rotation, replay detection), logout, users
      dependencies.py  get_current_user, require_roles(...)
      routes.py        /auth/*, /users/*
      cli.py           create-owner (idempotent, advisory-locked); reset-password (operator)
    audit/
      models.py        AuditLog
      service.py       record(...) (writes in the caller's transaction)
    products/
      models.py        ProductCategory, Product
      schemas.py
      service.py       catalogue rules: SKU uniqueness, unit precision, state transitions
      routes.py        /categories/*, /products/*
    settings/          NEW (small)  GET /settings/store
```

Dependency direction: `products` and `auth` call `audit.service`. `products` uses `auth`
only through `require_roles`. No module queries another module's tables.

## 3. Database migration plan

Two new revisions after `0001`. Every revision has a working `downgrade()`, and the
migration tests (§11) cover both.

### 3.1 Revision `0002_auth_and_audit`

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

CREATE TABLE refresh_token_families (         -- one row per login session (ADR 0006)
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        uuid        NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  expires_at     timestamptz NOT NULL,        -- absolute: login + 7 days, never extended
  revoked_at     timestamptz NULL,
  revoked_reason varchar(32) NULL
                 CHECK (revoked_reason IN ('logout','replay_detected','user_inactive',
                                           'password_reset')),
  created_at     timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_refresh_token_families_revocation
    CHECK ((revoked_at IS NULL) = (revoked_reason IS NULL))
);
CREATE INDEX ix_refresh_token_families_user_id ON refresh_token_families (user_id);

CREATE TABLE refresh_tokens (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  family_id   uuid        NOT NULL REFERENCES refresh_token_families(id) ON DELETE RESTRICT,
  token_hash  char(64)    NOT NULL,           -- SHA-256 hex; raw token never stored
  used_at     timestamptz NULL,               -- set exactly once, on rotation
  created_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_refresh_tokens_token_hash UNIQUE (token_hash)
);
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

Downgrade: drop `audit_logs`, `login_attempts`, `refresh_tokens`, `refresh_token_families`,
`users`, then the `user_role` type.

### 3.2 Revision `0003_product_catalogue`

```sql
-- Preflight and extension: see §3.3
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Price domain (ADR 0007; explicit deviation from SRS 6.2's NUMERIC(12,2)).
-- Rejects NaN/infinity and over-precise values instead of rounding them.
CREATE DOMAIN money_amount AS numeric
  CONSTRAINT money_amount_finite
    CHECK (VALUE NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
  CONSTRAINT money_amount_two_decimals
    CHECK (VALUE = round(VALUE, 2))
  CONSTRAINT money_amount_range
    CHECK (VALUE BETWEEN -9999999999.99 AND 9999999999.99);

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
  selling_price money_amount  NOT NULL CONSTRAINT ck_products_selling_price_non_negative
                              CHECK (selling_price >= 0),
  cost_price    money_amount  NOT NULL CONSTRAINT ck_products_cost_price_non_negative
                              CHECK (cost_price >= 0),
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

- **`money_amount` in the ORM:** models declare price columns as
  `postgresql.DOMAIN("money_amount", Numeric(asdecimal=True), create_type=False)`.
  - **Verified (SQLAlchemy 2.0.59, Alembic 1.20.1, PostgreSQL 17.12):** with this type,
    Alembic autogenerate reports **no differences**; with plain `Numeric` it reports a
    false type change on every run. The ORM round-trips `Decimal("45.00")`.
  - **No duplicate DDL:** `create_type=False` keeps SQLAlchemy from emitting its own
    `CREATE DOMAIN`, so the named-constraint DDL above is the only definition.
- **Price layers:**
  1. `validate_price` (backend) rejects bad input with 422 `invalid_price` before any SQL
     and quantises accepted values to scale 2.
  2. The domain and the column checks are the database backstop. An `IntegrityError` on
     `money_amount_*` or `ck_products_*_price_non_negative` is mapped to 422
     `invalid_price`, never 500.
- **SRS deviation note:** the migration's docstring records the deviation from SRS 6.2.
- **Downgrade:** drop `products`, `product_categories` and the `money_amount` domain. The
  `pg_trgm` extension is left installed: it may predate this revision, it holds no data,
  and dropping a shared extension could break other objects.

### 3.3 `pg_trgm`: availability and failure handling

- **Availability:**
  - `pg_trgm` is a standard PostgreSQL contrib module, included in the official
    `postgres:17-alpine` image. On PostgreSQL 17.12 here it is available at version 1.6;
  - the major managed services (Amazon RDS/Aurora, Google Cloud SQL, Azure Database for
    PostgreSQL) support it;
  - self-managed servers need the `postgresql-contrib` package (or the distribution's
    equivalent).
- **Privileges:** `pg_trgm` is a *trusted* extension (PostgreSQL 13+; verified
  `trusted = t`), so any role with `CREATE` privilege on the database can install it.
  Superuser is not required. The development role is the database owner.
- **Preflight in the migration:** before `CREATE EXTENSION`, revision `0003` checks
  `pg_available_extensions`.
  - **Not available:** the migration aborts with "PostgreSQL extension pg_trgm is not
    available on this server. Install the contrib package (for example
    postgresql-contrib) or use an image that includes it, then re-run `alembic upgrade
    head`."
  - **Privilege error on `CREATE EXTENSION`:** the error is re-raised as "Could not create
    extension pg_trgm: the migration role needs CREATE privilege on the database (pg_trgm
    is a trusted extension since PostgreSQL 13)."
- **Atomic:** PostgreSQL DDL is transactional and Alembic runs each revision in a
  transaction, so a failed `0003` leaves the database exactly at `0002`, with no partial
  tables.
- **What the user sees:** `backend/scripts/dev-start.sh` retries and then starts the API.
  `GET /health/ready` reports `migrations pending` (503) and the UI shows "Migrations
  pending". The log contains the message above.
- **No silent degradation:** the migration does not skip the trigram indexes when the
  extension is missing. Search would still work, but slowly and differently from tested
  behaviour, so a clear failure is preferred to a quietly different schema.

### 3.4 Deviations from the SRS tables

| Change | Reason |
|---|---|
| `refresh_token_families`, `refresh_tokens`, `login_attempts` tables | ADR 0006 B: per-session locking, rotation and replay detection, and rate limiting without Redis. |
| `money_amount` domain for prices instead of `NUMERIC(12,2)`: **explicit technical deviation from SRS 6.2, approved by the project owner 2026-12-21** | The only database-level protection against silently rounded prices (ADR 0007). Same precision (2 places) and range (±9,999,999,999.99); NaN/±Infinity and over-precise values are rejected instead of rounded. SRS not modified. |
| `product_categories.updated_at` | Consistency with other mutable tables; edits are also audited. |
| `audit_logs.entity_id` nullable | A failed login with an unknown email has no entity. |
| Case-insensitive unique category names | Prevents "Dairy" and "dairy" coexisting. |
| `products.reorder_level` default 0 | A new product may have no reorder threshold yet. |

## 4. API contract (all under `/api/v1`)

Errors use the Phase 1 envelope (ADR 0005). Money and quantities are JSON strings (ADR 0008).

| Method & path | Roles | Purpose | Success | Notable errors |
|---|---|---|---|---|
| `POST /auth/login` | public | Email + password → access token; sets refresh cookie | 200 | 401 `invalid_credentials`, 429 `rate_limited` |
| `POST /auth/refresh` | refresh cookie | Rotate refresh token → new access token (§5.1) | 200 | 401 `invalid_refresh_token`, 403 `origin_not_allowed`, 503 `service_unavailable` |
| `POST /auth/logout` | refresh cookie (optional) | Revoke session, clear cookie (§5.3) | 204 (always, except origin) | 403 `origin_not_allowed` |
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
| `GET /products/search?q=` | any | Name contains `q` or SKU starts with `q` (case-insensitive), active only unless `status` given; ranked: exact SKU, SKU prefix, name | 200 | 422 (empty `q`) |
| `GET /products/{id}` | any | Product details (active or inactive) | 200 | 404 |
| `POST /products` | OWNER | Create product (active) | 201 | 409 `sku_conflict`, 422 |
| `PATCH /products/{id}` | OWNER | Edit fields (not `is_active`) | 200 | 409, 422 |
| `POST /products/{id}/deactivate` | OWNER | Active → inactive (§7) | 200 | 401, 403, 404 |
| `POST /products/{id}/reactivate` | OWNER | Inactive → active (§7) | 200 | 401, 403, 404 |
| `GET /settings/store` | any authenticated | Read-only `{timezone, currency, locale}` (§8) | 200 | 401 |

Authentication failures: 401 `unauthorized` (missing, malformed or invalid token) or
401 `token_expired`; wrong role: 403 `forbidden`. Pagination: `limit` (default 25,
maximum 100) and `offset`; responses are `{items, total, limit, offset}`. Search escapes
`%` and `_` in `q`. There are no `DELETE` endpoints for users, categories or products
(A12 for products; users and categories by the same principle).

**Field rules (proposed):**
- **SKU:** trimmed and upper-cased, 1–64 characters from `A–Z 0–9 . _ -`; unique across
  active *and* inactive products.
- **Product name:** 1–200 characters. **Category name:** 1–80, unique ignoring case.
- **Prices:** `validate_price` requires a finite value (no NaN or ±Infinity), ≥ 0, with at
  most 2 decimal places and within ±9,999,999,999.99. Anything else gives 422
  `invalid_price`; values are never rounded (ADR 0007). Accepted prices are quantised to
  2 places before storage. A database-level rejection is also mapped to 422
  `invalid_price` (§3.2).
- **`reorder_level`:** validated by `validate_quantity(..., allow_zero=True)` against the
  product's unit (ADR 0008). A unit change revalidates the existing `reorder_level`.
- **Warning days:** an integer from 0 to 365.

## 5. Session lifecycle

Full rules are in ADR 0006 B; the essentials:

### 5.1 Refresh concurrency (finding 1)

- **One transaction, family lock first:** `/auth/refresh` locks the session's
  `refresh_token_families` row (`SELECT … FOR UPDATE`) before re-reading the token, so
  all operations on one session are serialised.
- **Single-use:** the token is consumed with a conditional
  `UPDATE … SET used_at = now() WHERE id = :id AND used_at IS NULL`, which must affect
  exactly one row.
- **Concurrent requests with the same token:** the second waits for the first to commit,
  then finds the token used and takes the replay path. That revokes the family,
  including the token just issued. **At most one refresh ever succeeds**, and a race
  ends the session.
- **Replay is atomic:** revocation and its audit row are committed together *before* 401
  is returned. A failed commit changes nothing.
- **Lock timeout:** 5 s, then 503 with no state change.

### 5.2 Lost refresh response (finding 2)

- **No grace period:** single-use tokens and replay detection stay in place.
- **If rotation committed but the browser never processed the response,** its next
  refresh presents the old token. That is treated as a replay: the session is revoked,
  `auth.refresh_reuse_detected` is audited, and the user is sent to `/login` with "Your
  session ended. Please sign in again."
- **If only the body was lost but `Set-Cookie` was applied,** the next refresh succeeds.
- **Mitigation in the frontend:**
  - an in-flight refresh is never aborted;
  - refreshes are serialised per tab and across tabs (Web Locks);
  - a refresh is never retried automatically after a network error.
- **Audit meaning:** the replay event means "possible theft *or* a lost response", with
  IP and User-Agent recorded.

### 5.3 Logout (finding 3)

- **Always clears the cookie:** idempotent, always 204, and the cookie is cleared with
  matching attributes, except when the `Origin` check fails (403, nothing changed).
- **Per state:**
  - valid or already-used token in an active family: revoke the session and audit
    `auth.logout`;
  - expired family, revoked family, unknown token or no cookie: no database change and no
    audit.
- **No bearer token needed.** The frontend clears local session state and goes to
  `/login` whatever the outcome.

## 6. Owner bootstrap and first login (finding 4)

Full rules are in ADR 0006 B ("Owner bootstrap and first login"); this is the procedure
the README's new "First-time setup" section will document:

1. Start the stack: `docker compose up --build` and wait until all services are healthy
   (`GET /api/v1/health/ready` returns 200).
2. Create the owner:
   `docker compose exec backend python -m app.modules.auth.cli create-owner --email owner@example.com --name "Store Owner"`
   and enter the password twice when prompted. Use `--password-stdin` for scripted
   setups. The password is never passed as an argument.
3. Open `http://localhost:5173`. Unauthenticated visitors are sent to `/login`; sign in
   with the owner's email and password. The app opens on Overview.
4. Go to **Settings → Users** to create `INVENTORY_STAFF` accounts.

**Command behaviour:**
- exit 0 when the owner is created;
- exit 0 with no changes when an active owner already exists (idempotent; never modifies
  an existing account);
- exit 1 on invalid input;
- exit 2 when the database is unreachable or not at the latest migration;
- concurrent runs are serialised by an advisory lock;
- audited as `auth.owner_bootstrapped`.

### 6.1 Operator password recovery

For a user who cannot sign in, typically the only owner (full safeguards in ADR 0006 B,
"Operator password recovery"):

```
docker compose exec backend python -m app.modules.auth.cli reset-password --email owner@example.com
```

- **Shows the target first:** it prints the account (name, email, role, active status).
- **Explicit confirmation:** the operator must type the email again; for scripted use with
  `--password-stdin`, `--confirm <same email>` is required instead.
- **New password:** from a hidden prompt (twice) or standard input, never an argument.
- **In one transaction:** updates the password, revokes all of the user's sessions, clears
  their failed-login records, and writes the audit event `auth.operator_password_reset`.
- **What it never does:** create users, create an owner, or change role, status, email or
  name.
- **Exit codes:** 0 reset; 1 unknown user, invalid password, missing or mismatched
  confirmation, or aborted; 2 database not ready.

## 7. Product state transitions (finding 6)

```
        create (POST /products)
                 │
                 ▼
            ┌────────┐  POST …/deactivate  ┌──────────┐
            │ active │ ──────────────────▶ │ inactive │
            └────────┘ ◀────────────────── └──────────┘
                         POST …/reactivate
```

| Request | Current state | Effect | Audit | Response |
|---|---|---|---|---|
| `POST /products/{id}/deactivate` | active | `is_active = false`, `updated_at` set | `product.deactivated` (`old_values {is_active: true}`, `new_values {is_active: false}`, optional `reason`) | 200, updated product |
| `POST /products/{id}/deactivate` | inactive | none (idempotent) | none | 200, unchanged product |
| `POST /products/{id}/reactivate` | inactive | `is_active = true`, `updated_at` set | `product.reactivated` | 200, updated product |
| `POST /products/{id}/reactivate` | active | none (idempotent) | none | 200, unchanged product |
| either | unknown id | none | none | 404 `not_found` |
| either | any, caller is staff / anonymous | none | none | 403 `forbidden` / 401 |

- **Optional reason:** both endpoints accept a body `{"reason": "…"}` (≤ 500 characters),
  recorded in `audit_logs.reason`.
- **Row lock:** the service locks the product row (`SELECT … FOR UPDATE`), so concurrent
  identical requests produce exactly one state change and one audit row.
- **No deletion:** the database row, SKU and all history are kept (A12).
- **Visibility of inactive products:**
  - hidden from `GET /products` and search by default;
  - shown with `status=inactive` or `status=all`;
  - always available through `GET /products/{id}`.

  In Phase 4 the POS will refuse inactive products.
- **Editing:** an inactive product can still be edited (`PATCH`), so details can be
  corrected before reactivation. `PATCH` cannot change `is_active`; only the two
  transition endpoints can.
- **SKUs stay reserved:** creating a product with the SKU of an *inactive* product returns
  409 `sku_conflict` with the existing product's id in `details`, so the owner can
  reactivate it instead of creating a duplicate.

## 8. Store settings versus the Settings interface (finding 5)

| Surface | Who | What |
|---|---|---|
| `GET /api/v1/settings/store` | Both roles (any authenticated user) | **Read-only** `{timezone: "Asia/Kolkata", currency: "INR", locale: "en-IN"}`. Every page needs it to format times and money; it exposes no secrets. |
| `/settings` page (Settings management interface) | `OWNER` only | Users (manage), Categories (create, rename, warning windows), Store (timezone and currency **displayed**, not editable). |
| Changing timezone or currency | Nobody, through the API | Deployment configuration (`STORE_TIMEZONE`, `STORE_CURRENCY`; ADR 0007). |

- **Staff:** they see no Settings navigation item. Opening `/settings` directly shows "You
  don't have access to this page", and the page makes no owner-only API calls. The backend
  would return 403 anyway.
- **Category data:** staff still read categories through `GET /categories`, for example to
  filter products.

## 9. Configuration (new environment variables)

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

## 10. Frontend

- **Auth state (`features/auth`):**
  - the access token lives in a memory-only store;
  - `AuthProvider` tries `/auth/refresh` on start, then exposes `user`, `status`, `login`
    and `logout`;
  - `apiRequest` adds the bearer token and, on a 401, makes **one** shared refresh attempt
    and retries once.
- **Refresh discipline (§5.2):**
  - refreshes are serialised per tab (one shared promise) and across tabs
    (`navigator.locks.request("reorderly-auth-refresh", …)`);
  - an in-flight refresh is never aborted;
  - no automatic retry after a network error;
  - a failed refresh signs the user out, with the "session ended" message on the login
    page.
- **Logout:** calls `/auth/logout`, then always clears local state and the query cache and
  goes to `/login`.
- **Routing:**
  - `/login` is public; everything else is behind `RequireAuth`;
  - `/settings` is also behind `RequireRole("OWNER")`, which renders the no-access screen
    for staff;
  - navigation items declare their roles.
- **Login page:** shows static "First-time setup" help pointing to the README (§6).
- **Products page:**
  - a table with debounced search, a status filter and pagination;
  - owners get create/edit dialogs (unit selector, precision hints that mirror ADR 0008
    while the backend stays authoritative) and deactivate/reactivate with confirmation
    and an optional reason;
  - staff see the same data with no edit controls.
- **Settings page (owner only):** Users, Categories, Store (read-only).
- **Formatting (`lib/format.ts`):**
  - money with `Intl.NumberFormat("en-IN", {currency: "INR"})`;
  - dates with `Intl.DateTimeFormat("en-IN", {timeZone})` using the store timezone from
    `/settings/store`;
  - quantities with the unit's precision.

  The Phase 1 status card switches to the store timezone.
- **New dependencies:** the shadcn/ui components Button, Input, Label, Select, Dialog,
  AlertDialog and Table, which bring their Radix UI packages. No form library.

## 11. Test isolation (finding 7)

**Problem:** migration tests downgrade the schema to base and upgrade it again. That drops
every table, including the seeded categories, and re-seeds them with **new** ids. On the
same database as the data tests, that could interfere with fixtures, snapshots and any
test running afterwards.

**Design:**
1. **Separate databases.**
   - **Data tests** use `reorderly_test`, migrated to head **once per session** and never
     downgraded during the session.
   - **Schema-changing tests** use a separate database, `reorderly_migrations_test`: the
     round trip 0001 → 0003 → base → head, the "migrations not applied" readiness test, and
     the "migrations from inside a running event loop" test.

   `ensure_test_database_exists` creates both on demand (only `*_test` names; nothing is
   ever dropped).
2. **Category snapshot:** immediately after `reorderly_test` reaches head, the session
   reads all `product_categories` rows (all columns, including ids and timestamps) into a
   snapshot. A test asserts the snapshot equals the SRS defaults.
3. **Reset before every data test, not after:** an autouse fixture runs
   `TRUNCATE audit_logs, login_attempts, refresh_tokens, refresh_token_families, products, product_categories, users RESTART IDENTITY CASCADE`,
   then re-inserts the snapshot rows with their original ids. Resetting at setup means a
   test that crashed, or was interrupted mid-teardown, cannot leak state into the next one.
4. **Safety checks in the fixture:** it refuses to run unless the database name ends in
   `_test` and the database is at the expected head revision. If the database is not at
   head, it fails loudly rather than truncating a half-migrated schema.
5. **Serial execution:** the suite runs serially. Running it in parallel against one
   database (for example with `pytest-xdist`) is not supported, and `conftest.py`
   refuses to run if it detects xdist workers.
6. **Concurrency tests:** tests that open several connections (concurrent refresh,
   concurrent bootstrap) commit real rows. The next test's setup truncation removes them.

The Phase 1 test asserting "no business tables" is replaced by one asserting the exact
table set at head on the migrations database.

## 12. Tests

**Backend (pytest, real PostgreSQL):**
- **Passwords:** Argon2id hash and verify, rehash on login when parameters change, length
  limits.
- **Login:** success; one generic failure for unknown email, wrong password and inactive
  user; rate limit triggers on the 6th failure within the window and resets after a
  success; audit events written.
- **Tokens:** expired, tampered, wrong type, wrong audience and missing tokens → 401;
  deactivation and role changes take effect on the next request (A8).
- **Refresh:**
  - rotation works and the old token stops working;
  - replay revokes the whole family, **including a token issued moments before**;
  - replay of an *older* token while a newer one is being rotated;
  - **two concurrent refreshes with the same token, on separate connections, give
    exactly one 200 and leave the family revoked**;
  - replay revocation and its audit row are both present after the 401 (committed);
  - the lock timeout gives 503 with no state change;
  - the absolute lifetime is not extended by rotation;
  - a wrong or missing `Origin` → 403.
- **Lost response:** rotate, discard the response, present the old token: 401, family
  revoked, `auth.refresh_reuse_detected` audited.
- **Logout:** each row of the ADR 0006 logout table (valid, used, expired, revoked,
  unknown, missing, bad `Origin`). The cookie-clearing header has the right attributes,
  and calling logout twice is idempotent.
- **Owner bootstrap:** creates the owner (exit 0); a second run is a no-op (exit 0) and
  the existing password still works; two concurrent runs create exactly one owner;
  invalid input gives exit 1; a database not at head gives exit 2 with no changes; there
  is no password argument.
- **User management:** owner-only; email conflict; last-owner and self-demotion
  protections; password reset and deactivation revoke all sessions.
- **Permission matrix:** every route tested against anonymous, staff and owner callers,
  including `GET /settings/store` for both roles.
- **Quantities (ADR 0008):** every unit at its precision boundary, negative values, the
  range limit, and the CHECK backstop.
- **Prices:**
  - `validate_price` rejects `1.005`, negatives, NaN, ±Infinity and values above
    9,999,999,999.99, and accepts `12.5` (stored as `12.50`);
  - **at database level, direct SQL inserts into `products.selling_price` of `1.005`,
    `NaN`, `Infinity`, `10000000000` and `-1.00` all fail with the named constraint**,
    and `12.500` is accepted;
  - a database-level price violation reaching the service is returned as 422
    `invalid_price`, not 500.
- **Schema drift:** at head, Alembic `compare_metadata` against the ORM metadata reports
  **no differences** (this catches a `money_amount` column declared as plain `Numeric`).
- **Operator `reset-password`:**
  - resets the password and revokes every session;
  - clears failed-login records;
  - audits `auth.operator_password_reset` with no password data;
  - an unknown email gives exit 1 with no changes;
  - a missing or mismatched confirmation (interactive and `--confirm`) gives exit 1
    with no changes;
  - an invalid password gives exit 1;
  - there is no password argument;
  - role, `is_active`, email and name are unchanged, and an inactive user stays
    inactive;
  - no user is ever created.
- **Catalogue:**
  - SKU normalisation and conflict, including against an inactive product;
  - seeded categories match the SRS defaults;
  - search ranking and wildcard escaping;
  - pagination;
  - every row of the §7 state-transition table, including idempotent repeats writing no
    audit, and concurrent deactivations producing one audit row;
  - audit entries recording only changed fields.
- **Store time:** `store_today()` across the IST midnight boundary (2026-12-21T18:29Z is
  21 December in IST; 18:31Z is 22 December).
- **Migrations (on `reorderly_migrations_test`):**
  - round trip;
  - exact table set at head;
  - `pg_trgm` installed at head;
  - the preflight message when the extension is unavailable (simulated by patching the
    availability query).
- **Test isolation:** a test that writes data is followed by one asserting a clean state;
  the category snapshot is restored with its original ids.

**Frontend (Vitest + React Testing Library):**
- **Login:** form, errors, rate-limit message, first-time-setup help.
- **Auth flow:**
  - refresh on start; a 401 triggering one shared refresh and a retry;
  - cross-tab lock used (Web Locks mocked);
  - no retry after a network error;
  - a failed refresh signs out with the "session ended" message;
  - the token is never written to storage.
- **Logout:** clears state even when the request fails.
- **Access:** route guards; `/settings` shows the no-access screen for staff without
  calling owner APIs.
- **Products:** list, search, pagination, create/edit with backend validation errors;
  deactivate/reactivate with confirmation; staff read-only view.
- **Settings:** the Users, Categories and Store (read-only) sections.
- **Formatters:** INR and IST.

**End-to-end (proposed, optional for Phase 2):** a first Playwright smoke test (log in
as owner → create a product → find it by search → log in as staff and confirm read-only
access).

## 13. Implementation order (small, reviewable commits)

1. Documentation: ADRs 0006–0008 and this specification.
2. Shared foundations: settings additions, `quantities.py`, `money.py`, `store_time.py`,
   `pagination.py`, `security.py`, the test-isolation fixtures (§11), with unit tests.
3. Migration `0002` + `auth` and `audit` modules + operator CLI (`create-owner`,
   `reset-password`) + tests.
4. Migration `0003` (with the `pg_trgm` preflight) + `products`/`categories` + `settings`
   modules + tests.
5. Frontend auth: token store, refresh discipline, provider, guards, login page.
6. Frontend Products and Settings pages, formatters, status card timezone.
7. README ("First-time setup"), AGENTS, `.env.example` updates; full validation; pull
   request.

Every commit keeps the application working and its tests passing.

## 14. Acceptance criteria

1. Both roles can log in; wrong credentials, inactive users and rate limiting behave as
   specified, with no user enumeration.
2. Every protected route returns 401 to anonymous callers and 403 to the wrong role,
   matching the ADR 0006 permission matrix (proven by tests).
3. Concurrent refreshes with the same token never both succeed; replay detection, family
   revocation and audit are committed together; a lost refresh response ends the session
   as specified, with no grace period.
4. Logout is idempotent and clears the cookie in every case listed in ADR 0006 (except a
   rejected `Origin`).
5. Owner bootstrap is idempotent and concurrency-safe, with no default credentials. The
   README documents the first-time setup and first login. Operator `reset-password`
   follows every safeguard in ADR 0006 and §6.1.
6. Owners manage users; the store can never lose its last active owner.
7. Owners create, edit, deactivate and reactivate products following §7. Staff have
   read-only access. No product is ever deleted.
8. Categories are seeded with the SRS defaults; only owners create them and edit
   warning windows.
9. Store settings are readable by both roles; the Settings interface is owner-only.
10. Search by name and SKU works and is case-insensitive; a missing `pg_trgm` fails the
    migration with the documented message.
11. Quantities follow ADR 0008; prices and quantities are never silently rounded. Prices
    are also protected at database level by the `money_amount` domain (NaN, ±Infinity,
    excess precision and out-of-range values rejected), and Alembic autogenerate reports
    no schema drift at head.
12. Tests are isolated as in §11: schema-changing tests never touch the data-test
    database, and every data test starts from a clean, seeded state.
13. Authentication, user management and catalogue changes are audited in the same
    transaction as the change.
14. Times display in Asia/Kolkata and money in ₹ with Indian digit grouping.
15. All backend and frontend tests, lint, type checks and the production build pass;
    Docker Compose starts healthy; CLAUDE.md and `docs/SRS.md` are unchanged.
