# ADR 0006: Authentication, sessions and role-based access control

- **Status:** Section A accepted by the project owner (2026-12-21). Section B is the
  *proposed* implementation, pending review of the Phase 2 specification
  ([docs/specs/phase-2-specification.md](../specs/phase-2-specification.md)).
- **Date:** 2026-12-21
- **Phase:** 2

## Context

FR-01 requires secure login and logout, password hashing, the roles `OWNER` and
`INVENTORY_STAFF`, owner-managed users and backend-enforced permissions. NFR-02 requires
every protected endpoint to enforce authentication and permissions. SRS section 15
requires secure password hashing, backend role checks and rate limits on authentication
endpoints. The SRS refers to a "cashier" in several places (for example `sales.cashier_id`)
but defines no cashier role, and its description of who manages the product catalogue is
inconsistent (section 2.2 versus 2.3).

## A. Decisions (accepted by the project owner)

| # | Decision | Rationale |
|---|---|---|
| A1 | **Two roles only: `OWNER` and `INVENTORY_STAFF`.** There is no separate `CASHIER` role. | Matches FR-01 and the `users.role` enum in SRS section 6.1. A third role would add permissions to maintain with no requirement behind it. |
| A2 | **Both roles may perform POS checkout.** "Cashier" in the SRS means whichever authenticated user performs the sale; `sales.cashier_id` (Phase 4) records that user. | Resolves the cashier/role mismatch without changing the SRS data model. In a single small store the owner also serves at the till. |
| A3 | **Short-lived JWT access tokens.** | Stateless verification on every request, with a short lifetime bounding the damage of a leaked token. |
| A4 | **Refresh tokens in secure `HttpOnly` cookies.** | JavaScript cannot read an `HttpOnly` cookie, so an XSS bug cannot steal the long-lived credential. |
| A5 | **Passwords hashed with Argon2id.** | Recommended by OWASP and RFC 9106: memory-hard, resistant to GPU and side-channel attacks. |
| A6 | **Role-based access control enforced on the backend.** The frontend only hides what a role cannot use; it never decides access. | NFR-02 and CLAUDE.md ("Do not implement business rules only in frontend code"). |
| A7 | **Product catalogue permissions:** `OWNER` has full product management (create, edit, deactivate). `INVENTORY_STAFF` has read-only access (list, search, view details). Creating and editing categories, including expiry warning windows, is `OWNER`-only. | Resolves the SRS 2.2/2.3 inconsistency in favour of the explicit role list (2.2); warning windows must be "configurable by the owner" (FR-07). |
| A8 | **Every protected request verifies the user's current status and role from the database**, not only from token claims. | A deactivated user or a changed role takes effect immediately rather than when the token expires. |
| A9 | **Refresh tokens are rotated on every use, with replay detection.** | A stolen refresh token is single-use; replaying a used token reveals the theft and ends the session. |
| A10 | **Owner bootstrap is safe and idempotent.** | Running the setup step twice, or twice at the same time, must never create a second owner, overwrite a password or fail destructively. |
| A11 | **Audit logs cover authentication, user management and catalogue changes.** | SRS NFR-09 ("Important business actions must be auditable") and section 6.9. |
| A12 | **Products are deactivated, never deleted.** | Products will be referenced by batches, sales and returns; deleting them would break historical records and price snapshots. |
| A13 | **All Phase 1 architecture and documentation decisions remain in force** (ADRs 0001–0005). | Continuity: Phase 2 builds on the foundation rather than reworking it. |

## B. Implementation (proposed)

### Tokens and sessions

- **Access token:** JWT signed with HS256 using `JWT_SECRET_KEY`. Lifetime **15 minutes**.
  Claims: `sub` (user id), `role`, `type=access`, `iat`, `exp`, `jti`, `iss`, `aud`. Sent as
  `Authorization: Bearer …`. The frontend keeps it **in memory only** (never
  `localStorage`/`sessionStorage`) and obtains a new one from `/auth/refresh` after a page
  reload.
- **Request authentication (A8):** the bearer dependency verifies the signature, expiry,
  `type`, `iss` and `aud`, then loads the user by `sub`. A missing or inactive user gives
  401; authorisation uses the **database** role, not the role claim. That claim is
  informational, for the UI.
- **Refresh token:** an opaque random value (256 bits from `secrets.token_urlsafe`), not a
  JWT. Only its SHA-256 hash is stored, in `refresh_tokens`, together with a `family_id`
  shared by every token descended from one login. Lifetime **7 days** from login; rotation
  does not extend the family beyond that (absolute session lifetime).
- **Cookie:** name `reorderly_refresh`, `HttpOnly`, `Secure`, `SameSite=Strict`,
  `Path=/api/v1/auth`. Browsers treat `http://localhost` as a secure context, so `Secure`
  works in local development.
- **Rotation and replay detection (A9):** `/auth/refresh` locks the presented token's row
  (`SELECT … FOR UPDATE`) and then:
  - **active:** marks it used, issues a new token in the same family, and returns a new
    access token;
  - **already used:** this is a replay, so every token in the family is revoked, an
    `auth.refresh_reuse_detected` audit event is written, and 401 is returned;
  - **expired, revoked or unknown, or the user is inactive:** 401.

  The row lock makes two simultaneous refreshes with the same token resolve
  deterministically: one wins, and the other is treated as a replay.
- **Logout:** revokes the presented token's whole family and clears the cookie.
  Idempotent (204 even if already logged out).
- **CSRF:** only `/auth/refresh` and `/auth/logout` read the cookie. They require
  `SameSite=Strict` and an `Origin` header listed in `CORS_ORIGINS`; other origins get 403.
  Every other endpoint authenticates with the bearer header, which browsers never attach
  automatically.

### Passwords

- `argon2-cffi` `PasswordHasher` (Argon2id) with the library's RFC 9106 defaults. Hashes
  are upgraded on successful login when parameters change (`check_needs_rehash`).
- Length 12–128 characters; no composition rules (NIST SP 800-63B).
- **No user enumeration:** an unknown email, a wrong password and an inactive account all
  return the same 401 `invalid_credentials`. A dummy hash is verified when the email is
  unknown, so timing does not reveal which case occurred.

### Login rate limiting (SRS section 15)

- PostgreSQL-backed (no Redis): failed attempts are recorded in `login_attempts`
  (normalised email, client IP, time).
- **5 failed attempts for the same email and IP within 15 minutes → 429
  `rate_limited`** with a `Retry-After` header. Checked before verifying the password, so a
  locked-out caller cannot keep testing passwords. A successful login deletes that
  email-and-IP's failures; rows older than the window are deleted as new failures are
  recorded.

### Owner bootstrap (A10)

- `docker compose exec backend python -m app.modules.auth.cli create-owner --email … --name …`.
  The password is read from an interactive prompt (entered twice) or, for scripted setups,
  from **standard input** (`--password-stdin`). It is never a command-line argument, so it
  cannot appear in shell history or process lists.
- **Idempotent:** if any active `OWNER` already exists, the command makes no changes,
  prints "An active owner already exists; nothing to do" and exits successfully. It never
  modifies or resets an existing account.
- **Concurrency-safe:** the check-and-insert runs in one transaction holding a PostgreSQL
  advisory lock, so two simultaneous runs cannot both create an owner.
- There is no self-registration and no default account or password anywhere.

### User management

- Emails are trimmed and lower-cased; uniqueness is enforced on the normalised value.
- Owners create users, edit name and role, deactivate and reactivate users, and reset
  passwords. Deactivation and password reset revoke all of that user's refresh tokens.
- **Last-owner protection:** an owner cannot deactivate or demote themselves, and no
  change may leave the store without an active owner. Both are checked inside the same
  transaction as the change, under a lock.
- Users are never deleted. Deactivation is the only removal, matching A12.

### Audit (A11)

`audit_logs` rows are written in the **same transaction** as the change they describe,
and the application never updates or deletes them. Passwords, password hashes and tokens
are never recorded.

| Area | Actions |
|---|---|
| Authentication | `auth.login_succeeded`, `auth.login_failed`, `auth.login_rate_limited`, `auth.logout`, `auth.refresh_reuse_detected`, `auth.owner_bootstrapped` |
| User management | `user.created`, `user.updated` (name/role), `user.deactivated`, `user.reactivated`, `user.password_reset` |
| Catalogue | `category.created`, `category.updated`, `product.created`, `product.updated`, `product.deactivated`, `product.reactivated` |

Updates store only the changed fields in `old_values`/`new_values`.

### Permission matrix (backend-enforced)

| Capability | OWNER | INVENTORY_STAFF |
|---|:-:|:-:|
| Log in, refresh, log out, view own profile | ✅ | ✅ |
| POS checkout (Phase 4) | ✅ | ✅ |
| List/search/view products and categories | ✅ | ✅ |
| Create/edit/deactivate/reactivate products | ✅ | ❌ |
| Create/edit categories and expiry warning windows | ✅ | ❌ |
| Manage users | ✅ | ❌ |
| View store settings | ✅ | ✅ |
| Approve batch overrides (Phase 4) | ✅ | ❌ |

Each route declares its roles with a `require_roles(...)` dependency, and a parametrised
test checks every route against anonymous, staff and owner callers.

### Secret configuration

- `JWT_SECRET_KEY` (at least 32 characters) is **required** when `ENVIRONMENT` is `test`
  or `production`; the application refuses to start without it.
- In `development` only, if it is unset, the backend generates a random key at startup
  and logs a warning. No secret is committed, and a fresh clone still starts with
  `docker compose up`. The cost is that development sessions end when the backend
  restarts. `.env.example` documents how to set a stable key.

## Consequences

- New dependencies: `PyJWT` and `argon2-cffi`.
- New tables beyond the SRS entity list: `refresh_tokens` and `login_attempts`.
- An access token stays usable for at most 15 minutes after logout. Because every
  request re-checks the user in the database (A8), deactivation and role changes take
  effect immediately.
