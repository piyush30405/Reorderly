# Phase 2 specification: authentication and product catalogue

- **Status:** Specification for review (revision 5). It corrects four errors in revision 4 and
  settles its open concurrency and security questions, keeping every decision approved with
  revision 3. No Phase 2 application code is written until this review is complete.
- **Date:** 2026-12-22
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

### Revision 4 changes (findings from the final review of revision 3)

| # | Finding | Resolved in |
|---|---|---|
| R4-1 | Replay detection could deadlock with user deactivation | §5.4; ADR 0006 "Lock strategy" |
| R4-2 | Concurrent changes could leave no active owner | §5.5; ADR 0006 "User management" |
| R4-3 | `reorder_level` accepted `NaN` at database level | §3.2; ADR 0008 "Database backstop" |
| R4-4 | Uvicorn's proxy-header support was assumed to be off by default | §9.1; ADR 0006 "Login rate limiting" |
| R4-5 | Shared client IP behind the Vite proxy; production client-IP strategy | §9.1; ADR 0006 "Login rate limiting" |
| R4-6 | Wrong explanation of how the logout cookie is deleted | §5.3; ADR 0006 "Logout" |
| R4-7 | Overstated browser support for `Secure` cookies on localhost | §9.2; ADR 0006 "Browser support for local development" |

### Revision 5 changes (review of revision 4)

| # | Topic | Resolved in |
|---|---|---|
| R5-1 | Deactivated caller: 401 or 403 | §5.5; ADR 0006 "User management" |
| R5-2 | A temporary 503 on refresh must not sign the user out | §5.6, §10; ADR 0006 "Refresh responses and the cookie" |
| R5-3 | SQL example revoked sessions on every role change | ADR 0006 "User management" |
| R5-4 | Mislabelled test history | ADR 0006 "Evidence for the locking design" |
| R5-A | Concurrent logins and hash upgrades | §5.7; ADR 0006 "Login sequence" |
| R5-B | Bootstrap with an email that already exists | §6; ADR 0006 "Owner bootstrap and first login" |
| R5-C | Refresh 401 cases and cookie clearing | §5.6; ADR 0006 "Refresh responses and the cookie" |
| R5-D | Re-checking the owner in every owner-only change | §5.4, §5.5; ADR 0006 "Lock strategy", "User management" |
| R5-E | Lockout after an owner-initiated password reset | §5.7; ADR 0006 "User management" |
| R5-F | Simultaneous attempts against the login limit | §5.7; ADR 0006 "Login rate limiting" |
| R5-G | Meaning of `last_owner` | §5.5; ADR 0006 "User management" |
| R5-H | Numeric edge cases and database errors | §3.2, §4; ADR 0008 "Numeric edge cases never become a 500" |

### Amendment during M3 (owner review of the login implementation)

| # | Topic | Resolved in |
|---|---|---|
| M3-1 | A changed password hash is re-verified outside the locked transaction, never under the row lock; at most 3 locked rounds, then 503 | §5.7; ADR 0006 "Login sequence" |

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
only through `require_roles` and one service function that takes the owner lock and re-checks
the caller inside the transaction (§5.5). No module queries another module's tables.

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

CREATE TABLE login_attempts (                 -- failed and in-progress attempts (§5.7)
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email        varchar(254) NOT NULL,         -- normalised
  ip_address   inet         NOT NULL,
  attempted_at timestamptz  NOT NULL DEFAULT now(),
  failed_at    timestamptz  NULL              -- NULL while the password is being checked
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
  reorder_level numeric(12,3) NOT NULL DEFAULT 0
                CONSTRAINT ck_products_reorder_level_not_nan
                  CHECK (reorder_level <> 'NaN'::numeric)
                CONSTRAINT ck_products_reorder_level_non_negative
                  CHECK (reorder_level >= 0),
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
- **`reorder_level` and NaN:** the column stays `NUMERIC(12,3)` (ADR 0008 A3). PostgreSQL
  treats `NaN >= 0` and `NaN = trunc(NaN)` as true, so `NaN` needs its own constraint. The
  type itself rejects ±Infinity and out-of-range values, but with SQLSTATE 22003 and **no
  constraint name**. The service maps both kinds of error, 23514 on a
  `ck_products_reorder_level_*` constraint (`IntegrityError`) and 22003 (`DataError`), to 422
  `invalid_quantity`, never 500.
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
| `POST /auth/login` | public | Email + password → access token; sets refresh cookie | 200 | 401 `invalid_credentials`, 429 `rate_limited`, 503 `service_unavailable` |
| `POST /auth/refresh` | refresh cookie | Rotate refresh token → new access token (§5.1) | 200 | 401 `invalid_refresh_token` or `refresh_token_missing`, 403 `origin_not_allowed`, 503 `service_unavailable` (§5.6) |
| `POST /auth/logout` | refresh cookie (optional) | Revoke session, clear cookie (§5.3) | 204 (§5.3) | 403 `origin_not_allowed`, 503 `service_unavailable` |
| `GET /auth/me` | any | Current user | 200 | 401 |
| `GET /users` | OWNER | List users (paginated, filter `role`, `is_active`) | 200 | 401, 403 |
| `POST /users` | OWNER | Create user | 201 | 409 `email_conflict`, 422 |
| `GET /users/{id}` | OWNER | User details | 200 | 404 |
| `PATCH /users/{id}` | OWNER | Change `full_name`, `role`, `is_active` | 200 | 409 `self_change_not_allowed` or `last_owner` (§5.5), 422 |
| `POST /users/{id}/reset-password` | OWNER | Set a new password; revokes sessions and clears the user's failed-login records | 204 | 422 |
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
401 `token_expired`; wrong role: 403 `forbidden`. **Every owner-only change** (all `OWNER` rows
except `GET`) re-checks the caller inside its transaction and can also return 401, 403 or 503
(§5.5). A 503 `service_unavailable` means a database lock was not obtained within 5 s: no data
changed, and `Retry-After` is set. Pagination: `limit` (default 25,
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
- **Numeric input in general:** the request schema already rejects NaN and ±Infinity with 422
  `validation_error`, so through the API that code appears instead of `invalid_price` or
  `invalid_quantity`. Finite strings such as `"1e400"` do get past the schema. The validators
  therefore check the range **before** quantising; the other order crashed with a 500 in
  testing (ADR 0008).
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
  - a refresh is never retried automatically after a network error or a 500, only after the
    API's own 503, which guarantees the token was not consumed (§5.6).
- **Audit meaning:** the replay event means "possible theft *or* a lost response", with the
  client IP address recorded.
- **No User-Agent in authentication audits:** authentication audit events, this one included,
  record the client IP address only. The raw User-Agent header is never persisted in their
  metadata, because it may contain a password or other sensitive text. It is not hashed,
  truncated, partly redacted or logged instead (ADR 0006 "Audit (A11)").

### 5.3 Logout (finding 3)

- **Always clears the cookie, except when the `Origin` check fails** (403, nothing changed).
  Idempotent, 204. If the session lock is not obtained in 5 s, the response is 503: the cookie
  is still cleared, but **server-side revocation is not guaranteed**. Only 204 is a confirmed
  logout; on anything else the frontend signs out locally and says the server could not
  confirm it.
- **How deletion works:** the browser matches the cookie by name, domain and path. The
  clearing response repeats the name and `Path`, omits `Domain` like the original, and sets
  `Max-Age=0`. It also repeats `HttpOnly`, `Secure` and `SameSite` for consistency, although
  they are not part of the match.
- **Per state:**
  - valid or already-used token in an active family: revoke the session and audit
    `auth.logout`;
  - expired family, revoked family, unknown token or no cookie: no database change and no
    audit.
- **No bearer token needed.** The frontend clears local session state and goes to
  `/login` whatever the outcome.

### 5.4 Lock order (findings R4-1, R5-D)

Every transaction on users, sessions or the catalogue takes only the locks it needs, always in
this order:

1. the **owner lock**, one advisory lock: shared for every owner-only change, exclusive for a
   change to anyone's role or status, or the creation of an owner;
2. the target `users` row, **`FOR NO KEY UPDATE`**, never `FOR UPDATE`;
3. `refresh_token_families` rows, `FOR UPDATE`, in `id` order;
4. the product or category row;
5. inserts and updates, including the audit row.

- **Why `FOR NO KEY UPDATE`:** inserting an audit row makes PostgreSQL take `FOR KEY SHARE` on
  the referenced user. `FOR UPDATE` blocks that, which deadlocks a replay against a
  deactivation. `FOR NO KEY UPDATE` allows it, while still serialising two changes to the
  same user.
- **No upgrades:** shared or exclusive is decided from the request before anything is read.
- **New passwords are hashed before** the owner lock is taken.
- **`users.email` is not editable in Phase 2.** Updating it would take the stronger lock.
- The lock taken by each operation is listed in ADR 0006 "Lock strategy".

### 5.5 Owner authorisation and the last owner (findings R4-2, R5-1, R5-D, R5-G)

**Every owner-only change re-checks the caller inside its transaction,** after taking the owner
lock and reading fresh from the database: creating users, name edits, role changes,
deactivation, reactivation, password resets, and product and category changes. The lock is kept
until commit, so owner rights cannot be removed halfway through.

| Caller, once the lock is held | Response |
|---|---|
| Active `OWNER` | the change continues |
| Active, but no longer `OWNER` | 403 `forbidden` |
| Inactive | 401 `unauthorized`, as on any protected request |

**Invariant:** once the first owner exists, there is always at least one active `OWNER`.

| Situation, checked in this order | Response |
|---|---|
| Nothing would change | 200, no audit row |
| The caller would demote or deactivate themselves, even if other owners exist | 409 `self_change_not_allowed` |
| Changing someone else would leave no active owner | 409 `last_owner`: a safety net that should not occur through the API |

### 5.6 Refresh responses and the frontend (findings R5-2, R5-C)

| Response | Cookie | Meaning | Frontend |
|---|---|---|---|
| 401 `refresh_token_missing` | cleared | never signed in, or already signed out | `/login`, no message |
| 401 `invalid_refresh_token` | cleared | unknown, expired, revoked, replayed, or the user is inactive | `/login` with "Your session ended. Please sign in again." |
| 403 `origin_not_allowed` | untouched | request from another site | error; not a logout |
| 503 `service_unavailable` from the API | untouched | the token was **not** consumed | **stays signed in**; retries after `Retry-After`, at most twice |
| 500, a network error, or a 503 that is not the API's | untouched | outcome unknown | **stays signed in**; no automatic retry |

- **Only a 401 ends the session in the frontend.** If refresh still fails after the retries, the
  action fails with "The server is busy. Please try again." At startup, a "Can't reach the
  server" screen with a Retry button appears instead of the login page.
- **One public code for five invalid cases:** a token thief does not learn which applied. The
  exact reason is written to the server log, without the token.
- **Login, refresh and logout share one cross-tab lock,** so a late 401 in one tab cannot clear a
  cookie another tab has just received.

### 5.7 Login, hash upgrades and the login limit (findings R5-A, R5-E, R5-F)

1. **Reserve** an attempt in its own short transaction, under a lock for that email and IP.
   Failed **and in-progress** attempts count; at five, the response is 429.
2. **Verify** the password against the hash just read, with no transaction open.
3. **Lock** the user row `FOR NO KEY UPDATE` in a short transaction and read the hash and status
   again. An inactive account fails (401).
   - **Hash unchanged:** go to step 4 in this transaction.
   - **Hash changed:** end the transaction, releasing the lock. Then **verify the password
     against the new hash with no transaction open**: a hash upgrade by another correct login
     passes and step 3 runs again; a password reset does not (401).
   - **At most 3 locked rounds.** If the hash is still changing, the response is 503 with
     nothing committed and no token.
4. **Create** the session, clear the failed attempts and write the audit row, then issue the
   token.

- **Argon2id runs only between transactions**, never while one is open or the row is locked, so
  slow hashing cannot hold a lock. The final locked re-read is what makes a reset or deactivation
  impossible to bypass (ADR 0006 "Login sequence").

- **Exactly five wrong passwords** can be tested per window, however many arrive together.
- **Known trade-off:** correct logins hold a place while in progress. Six simultaneous correct
  logins for one email and IP give one 429, and after four failures only one of two succeeds.
- **Password resets, by an owner or an operator, clear that email's failed-login records for
  every IP.** Attempts still in progress stay counted.
- The five-per-15-minutes threshold and the shared-IP limitation in development (§9.1) are
  unchanged, and forwarded headers are still ignored.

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

**Command behaviour:** it never modifies an existing account.

| Situation, checked in this order | Effect | Exit code |
|---|---|---|
| Missing or unknown option, invalid email format, invalid name | none | 1 |
| Database configuration invalid, database unreachable, or not at the latest migration | none | 2 |
| An active owner exists, whether or not it has this email | none; the password is not asked for | 0 |
| No active owner, and the email belongs to a staff member or an inactive owner | none; the password is not asked for; asks for another email | 1 |
| Password length wrong, or the two entries differ | none | 1 |
| The owner lock is not obtained in 5 s | none | 2 |
| Under the lock: an active owner now exists | none | 0 |
| Under the lock: the email is now in use | none | 1 |
| Any other database error or unexpected error | none; only the error type is shown | 2 |
| No active owner, and the email is unused | owner created; audit `auth.owner_bootstrapped` | 0 |

- **Why the email is checked before the password:** both checks need only the options and
  the database, so the command refuses a used email before asking for a password. The
  operator does not type a password only to be told the email is taken, and a refused run
  never handles a password at all. ADR 0006 fixes only "options, readiness, active owner,
  then password"; this order is consistent with it.
- Both conditions (an active owner exists; the email is in use) are checked again under the
  exclusive owner lock (§5.4) in the transaction that inserts, so concurrent runs and
  user-management changes cannot interleave with them.
- Option errors must return 1, not `argparse`'s default of 2, and never repeat a rejected
  value.
- Error output names at most an exception type: never its message, a traceback, SQL, the
  database URL or a credential.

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
  confirmation, or aborted; 2 database not ready, or a lock not obtained in 5 s.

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
- **Owner re-check:** every catalogue change takes the shared owner lock and re-checks the
  caller first (§5.5).
- **Row lock:** the service then locks the product row (`SELECT … FOR UPDATE`), so concurrent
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
| `REFRESH_COOKIE_SECURE` | `true` | `false` is for local development only; the application refuses to start with it in `production` (§9.2) |
| `LOGIN_MAX_FAILED_ATTEMPTS` | `5` | Per email + IP; in effect per email in development (§9.1) |
| `LOGIN_ATTEMPT_WINDOW_SECONDS` | `900` | 15 minutes |
| `STORE_TIMEZONE` | `Asia/Kolkata` | Validated with `zoneinfo` |
| `STORE_CURRENCY` | `INR` | Only `INR` accepted for now |

### 9.1 Client IP and proxy headers (findings R4-4, R4-5)

- **Explicit in every start command.** Uvicorn 0.58.0 trusts `X-Forwarded-For` from loopback by
  default. Phase 2 adds `--no-proxy-headers` to `backend/scripts/dev-start.sh` and to the
  runtime `CMD` in `backend/Dockerfile`, so the client IP is always the direct peer and cannot
  be forged.
- **Shared IP in development.** Behind the Vite proxy every browser has the frontend
  container's address, so the login limit is in effect per email. Someone using the same
  machine who knows an email can lock that account out for 15 minutes at a time. This is
  accepted for development; the thresholds are unchanged.
- **Production (Phase 9):** one trusted reverse proxy that **overwrites** `X-Forwarded-For`, a
  backend reachable only through it, and
  `--proxy-headers --forwarded-allow-ips=<that proxy>`, never `*`. The full requirements are in
  ADR 0006 "Login rate limiting".

**Verified with Uvicorn 0.58.0, with the client sending `X-Forwarded-For`:**

| Options | Header sent | IP the application sees |
|---|---|---|
| defaults, peer is loopback | `6.6.6.6` (forged) | `6.6.6.6` |
| `--no-proxy-headers` | `6.6.6.6` (forged) | the real peer |
| `--no-proxy-headers`, with `FORWARDED_ALLOW_IPS=*` in the environment | `6.6.6.6` (forged) | the real peer |
| `--proxy-headers`, trusting only the proxy | `6.6.6.6, 203.0.113.9` (proxy appended the second) | `203.0.113.9` |
| `--proxy-headers`, trusting `*` | `6.6.6.6, 203.0.113.9` | `6.6.6.6` |
| `--proxy-headers`, peer not trusted | `6.6.6.6` (forged) | the real peer |

### 9.2 Browsers for local development (finding R4-7)

- **Supported:** Chromium-based browsers at `http://localhost:5173` (`Secure` cookie tested on
  Chromium 156).
- **Firefox:** expected to work according to MDN; not tested in this project.
- **Safari: not supported over plain HTTP.** MDN's compatibility data says it does not send
  `Secure` cookies to `http://localhost` (WebKit bug 281149), so sessions would end on reload.
- **Over HTTPS** this difference between browsers does not arise.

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
  - login and logout run under the same cross-tab lock, because they also write the cookie;
  - an in-flight refresh is never aborted;
  - **only a 401 signs the user out** (§5.6); a 503 from the API is retried at most twice, and
    a network error or 500 is not retried automatically.
- **Logout:** calls `/auth/logout`, then always clears local state and the query cache and
  goes to `/login`. Unless the response was 204, it says that the server could not confirm
  the logout.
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
6. **Concurrency tests:** tests that open several connections (refresh, bootstrap, and the
   lock-order and owner tests in §12) commit real rows. The next test's setup truncation removes them.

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
  unknown, missing, bad `Origin`). The clearing header has the same name and `Path` as the
  login cookie, no `Domain`, and `Max-Age=0`; calling logout twice is idempotent.
- **Concurrency:** every test in §12.1.
- **Refresh responses (§5.6):** each row of the table, checking the code and whether
  `Set-Cookie` is present. The replay row also checks the audit event, and the 503 row checks
  that the same token still works afterwards.
- **Login sequence (§5.7):** an outdated hash is upgraded once; a user deactivated between
  verification and the lock gets 401.
- **Login limit:** an interrupted attempt stays counted; a success clears only failed attempts;
  an owner's and an operator's password reset both clear the email's records for every IP.
- **Owner authorisation (§5.5):** for **every** owner-only change, a caller demoted after
  authentication gets 403, and a deactivated one gets 401, with nothing changed. A test fails
  if a new owner-only route lacks the re-check.
- **Last owner:** self-demotion and self-deactivation give 409 `self_change_not_allowed` with one
  owner and with two. `last_owner` is tested on the service function, because the API cannot
  reach it.
- **Role change without deactivation:** the user's sessions stay valid, and the new role applies
  on the next request.
- **Lock timeout:** for each kind of lock, a holder on another connection leads to 503 (or CLI
  exit 2) with no data changed.
- **No `FOR UPDATE` on `users`** in the emitted SQL.
- **Client IP (§9.1):** a real Uvicorn process started with `--no-proxy-headers` ignores a forged
  `X-Forwarded-For` from loopback, and `login_attempts` records the peer address. Both start
  commands contain the flag.
- **Cookie configuration (§9.2):** the application refuses to start with
  `REFRESH_COOKIE_SECURE=false` in `production`.
- **Owner bootstrap:** every row of the §6 table, including the exit code and that existing
  accounts are byte-for-byte unchanged; an email belonging to active staff, inactive staff, an
  inactive owner and an active owner; two concurrent runs create exactly one owner; a repeated
  run asks for no password; there is no password argument.
- **User management:** owner-only; email conflict; password reset and deactivation revoke all
  sessions.
- **Permission matrix:** every route tested against anonymous, staff and owner callers,
  including `GET /settings/store` for both roles.
- **Quantities (ADR 0008):** every unit at its precision boundary, negative values, the
  range limit, and non-finite values. **At database level, direct SQL inserts into
  `products.reorder_level` of `NaN` (for `PIECE` and `KG`), `-1`, and `1.5` for `PIECE` each fail
  with the named constraint**; `Infinity`, `-Infinity` and `1000000000` fail with SQLSTATE
  22003; `0.750` for `KG` is accepted.
- **Numeric errors never become a 500:** for prices and `reorder_level`, through the API: `NaN`,
  `Infinity` and `-Infinity` as numbers and strings, `1e400`, `"1e400"`, `"1E+999999"` and
  `"1e-400"` all give 422. With the validator bypassed, every database rejection above also
  gives 422 from the service.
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
  - no automatic retry after a network error, a 500, or a 503 without the API's error body;
  - **a 503 from the API keeps the user signed in**: retried at most twice, honouring
    `Retry-After`; then an error message, or the Retry screen at startup;
  - a 401 signs out, with the "session ended" message except for `refresh_token_missing`;
  - login, refresh and logout all use the cross-tab lock;
  - the token is never written to storage.
- **Logout:** clears state even when the request fails; shows the "could not confirm" message
  unless the response was 204.
- **Access:** route guards; `/settings` shows the no-access screen for staff without
  calling owner APIs.
- **Products:** list, search, pagination, create/edit with backend validation errors;
  deactivate/reactivate with confirmation; staff read-only view.
- **Settings:** the Users, Categories and Store (read-only) sections.
- **Formatters:** INR and IST.

**End-to-end (proposed, optional for Phase 2):** a first Playwright smoke test (log in
as owner → create a product → find it by search → log in as staff and confirm read-only
access).

### 12.1 Concurrency tests

Each runs on separate database connections, **in both orders** where the order can vary, with the
order forced by holding one transaction open. A = the acting owner, B = another owner, X = a
staff member. "Revoked" means the session can no longer be used.

**Status: C1, C9 and C11 exist as application tests.** C1 and C9 are in
`backend/tests/test_auth_concurrency.py` (added in M3); C11 is
`test_two_concurrent_runs_create_exactly_one_owner` in `backend/tests/test_auth_cli.py`
(added with the `create-owner` command). The other tests in this table depend on later
milestones and do not exist yet.
"Prototype" records whether a throwaway script running the same SQL (no HTTP, CLI, browser or
real password hashing) gave the expected result.

| # | Race | Expected responses | Expected database state | Expected audit events | Prototype |
|---|---|---|---|---|---|
| C1 | Two correct logins, outdated hash | 200 and 200 | two sessions; hash upgraded; no attempts left | `auth.login_succeeded` ×2 | as expected, 40 runs |
| C2a | Login with the old password; the reset commits first | 401 and 204 | no usable session; new hash; one failed attempt | `auth.login_failed`, `user.password_reset` | as expected, 60 runs |
| C2b | The same; the login commits first | 200 and 204 | its session revoked (`password_reset`); new hash; no attempts | `auth.login_succeeded`, `user.password_reset` | as expected, 20 runs |
| C3a | Refresh and logout, same token; refresh first | 200 and 204 | session revoked (`logout`), including the new token | `auth.logout` | as expected, 29 runs |
| C3b | The same; logout first | 401 and 204 | session revoked (`logout`) | `auth.logout`; **no** replay event | as expected, 31 runs |
| C4a | Refresh and deactivation of X; refresh first | 200 and 200 | X inactive; session revoked (`user_inactive`) | `user.deactivated` | as expected, 51 runs |
| C4b | The same; deactivation first | 401 and 200 | the same | `user.deactivated` | as expected, 9 runs |
| C5a | Logout and password reset of X; logout first | 204 and 204 | session revoked (`logout`); new hash | `auth.logout`, `user.password_reset` | as expected, 50 runs |
| C5b | The same; reset first | 204 and 204 | session revoked (`password_reset`); new hash | `user.password_reset` | as expected, 10 runs |
| C6 | A and B demote each other | one 200, one 403 | exactly one active owner | `user.updated` ×1 | as expected, 60 runs |
| C7a | A creates staff, B demotes A; creation first | 201 and 200 | staff exists; A is staff | `user.created`, `user.updated` | as expected, 26 runs |
| C7b | The same; demotion first | 403 and 200 | **no** new user; A is staff | `user.updated` | as expected, 34 runs |
| C8a | A resets X's password, B demotes A; reset first | 204 and 200 | X's new hash, sessions revoked; A is staff | `user.password_reset`, `user.updated` | as expected, 20 runs |
| C8b | The same; demotion first | 403 and 200 | X's hash and sessions unchanged; A is staff | `user.updated` | as expected, 40 runs |
| C9 | 20 simultaneous wrong passwords, same email and IP | 401 ×5, 429 ×15 | five failed attempts | `auth.login_failed` ×5, `auth.login_rate_limited` ×15 | as expected, 15 runs |
| C10 | `create-owner` and A creating an owner through the API, same email | exit 0 and 201 | the API's owner only; nothing changed by the CLI | `user.created` | as expected, 40 runs |
| C11 | Two `create-owner` runs, no owner yet | exit 0 and 0 | exactly one owner | `auth.owner_bootstrapped` ×1 | as expected, 40 runs |
| C12 | `create-owner` while the only owner is being reactivated (by a script holding the owner lock) | exit 0 | one active owner, none created | none | as expected, 40 runs |
| C13a | Replay and deactivation of X; replay first | 401 and 200 | session revoked (`replay_detected`); X inactive | `auth.refresh_reuse_detected`, `user.deactivated` | as expected, 33 runs |
| C13b | The same; deactivation first | 401 and 200 | session revoked (`user_inactive`); X inactive | `user.deactivated`; **no** replay event, because the session was already revoked | as expected, 7 runs |
| C14 | Two refreshes with the same token | one 200, one 401 | session revoked (`replay_detected`) | `auth.refresh_reuse_detected` | as expected, 40 runs |
| C15a | A edits a product, B demotes A; edit first | 200 and 200 | product changed; A is staff | `product.updated`, `user.updated` | as expected, 30 runs |
| C15b | The same; demotion first | 403 and 200 | product unchanged; A is staff | `user.updated` | as expected, 30 runs |

- **C10** cannot have another outcome: the API needs an active owner, and `create-owner` does
  nothing when one exists.
- **Mixed load:** all operations at random from 16 connections, asserting no deadlock, always at
  least one active owner, and no usable session for an inactive user. Prototype: 2,547
  operations in 14 s, all three held.

## 13. Implementation order (small, reviewable commits)

1. Documentation: ADRs 0006–0008 and this specification.
2. Shared foundations: settings additions, `quantities.py`, `money.py`, `store_time.py`,
   `pagination.py`, `security.py`, the test-isolation fixtures (§11), with unit tests.
3. Migration `0002` + `auth` and `audit` modules + operator CLI (`create-owner`,
   `reset-password`) + `--no-proxy-headers` in both backend start commands (§9.1) + tests.
4. Migration `0003` (with the `pg_trgm` preflight) + `products`/`categories` + `settings`
   modules + tests.
5. Frontend auth: token store, refresh discipline, provider, guards, login page.
6. Frontend Products and Settings pages, formatters, status card timezone.
7. README ("First-time setup", supported development browsers), AGENTS, `.env.example`
   updates; full validation; pull request.

Every commit keeps the application working and its tests passing.

## 14. Acceptance criteria

1. Both roles can log in; wrong credentials, inactive users and rate limiting behave as
   specified, with no user enumeration.
2. Every protected route returns 401 to anonymous callers and 403 to the wrong role,
   matching the ADR 0006 permission matrix (proven by tests).
3. Concurrent refreshes with the same token never both succeed; replay detection, family
   revocation and audit are committed together; a lost refresh response ends the session
   as specified, with no grace period.
   Replay detection, logout, login, deactivation and password reset follow one lock order
   (§5.4) and do not deadlock with each other. No session created with an old password
   survives a password reset, and two correct logins never fail each other because a hash was
   upgraded.
4. Logout is idempotent and clears the cookie in every case listed in ADR 0006 (except a
   rejected `Origin`).
5. Owner bootstrap is idempotent and concurrency-safe, with no default credentials. The
   README documents the first-time setup and first login. Operator `reset-password`
   follows every safeguard in ADR 0006 and §6.1.
6. Owners manage users. Through the API and CLI the store can never lose its last active
   owner, including when owners act at the same moment. No owner-only change completes after
   the caller has lost owner rights (§5.5).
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
    no schema drift at head. `products.reorder_level` also rejects `NaN` at database level
    and stays `NUMERIC(12,3)`. No numeric input or numeric database error causes a 500.
12. Tests are isolated as in §11: schema-changing tests never touch the data-test
    database, and every data test starts from a clean, seeded state.
13. Authentication, user management and catalogue changes are audited in the same
    transaction as the change.
14. Times display in Asia/Kolkata and money in ₹ with Indian digit grouping.
15. All backend and frontend tests, lint, type checks and the production build pass;
    Docker Compose starts healthy; CLAUDE.md and `docs/SRS.md` are unchanged.
16. Every backend start command sets Uvicorn's proxy-header behaviour explicitly, and a
    forged `X-Forwarded-For` never reaches the rate limiter or the audit log (§9.1).
17. The README names the supported development browsers and does not claim Safari support
    over plain HTTP (§9.2).
18. A temporary 503 never signs a user out or clears the refresh cookie on refresh; only a 401
    does (§5.6).
19. No more than five wrong passwords can be tested per email and IP in 15 minutes, however many
    requests arrive together (§5.7).
20. Every concurrency test in §12.1 passes, in both orders where the order can vary.
