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
- **Sessions are refresh-token families.** Each login creates one row in
  `refresh_token_families`: owner (`user_id`), absolute expiry (`expires_at`, login +
  7 days, never extended by rotation), and `revoked_at`/`revoked_reason`. Each refresh
  token belongs to one family.
- **Refresh token:** an opaque random value (256 bits from `secrets.token_urlsafe`), not a
  JWT. Only its SHA-256 hash is stored, in `refresh_tokens` (`family_id`, `token_hash`,
  `used_at`).
- **A refresh token is valid only if all of these hold:** its `used_at` is null; its
  family is not revoked and not expired; and the family's user exists and is active.
  Revoking a family therefore invalidates every token in it at once, including tokens
  issued moments earlier.
- **Cookie:** name `reorderly_refresh`, `HttpOnly`, `Secure`, `SameSite=Strict`,
  `Path=/api/v1/auth`. Browsers treat `http://localhost` as a secure context, so `Secure`
  works in local development.
- **CSRF:** only `/auth/refresh` and `/auth/logout` read the cookie. They require
  `SameSite=Strict` and an `Origin` header listed in `CORS_ORIGINS`; other origins get 403
  `origin_not_allowed` and nothing is changed. Every other endpoint authenticates with the
  bearer header, which browsers never attach automatically.

### Refresh: transaction and locking (A9)

Every operation that changes a session takes the **family row lock first**: refresh,
replay revocation, logout, and user deactivation or password reset. All changes to one
session are therefore serialised. `POST /auth/refresh` runs in **one database transaction**
(PostgreSQL's default READ COMMITTED isolation, with `SET LOCAL lock_timeout = '5s'`):

1. Check `Origin`. Read the cookie; if it is missing, return 401 `invalid_refresh_token`.
2. Hash the token and look it up **without a lock**
   (`SELECT id, family_id FROM refresh_tokens WHERE token_hash = :hash`). If it is not
   found, return 401; there is nothing to lock or audit.
3. **Lock the family:** `SELECT … FROM refresh_token_families WHERE id = :family_id FOR UPDATE`.
   A concurrent request presenting any token of the same family waits here until this
   transaction commits or rolls back.
4. **Re-read the token's state after acquiring the lock**
   (`SELECT used_at FROM refresh_tokens WHERE id = :id`), so the decision is based on
   whatever an earlier holder of the lock committed. Read the user's `is_active`.
5. Decide:

   | State after the lock | Changes (same transaction) | Response |
   |---|---|---|
   | Family revoked or expired | none | 401 `invalid_refresh_token` |
   | User missing or inactive | family revoked (`user_inactive`) | 401 `invalid_refresh_token` |
   | Token already used (**replay**) | family revoked (`replay_detected`) **and** audit `auth.refresh_reuse_detected` | 401 `invalid_refresh_token` |
   | Token unused | `UPDATE refresh_tokens SET used_at = now() WHERE id = :id AND used_at IS NULL` (must affect exactly 1 row, else abort), then insert the new token in the same family | 200, new access token, `Set-Cookie` with the new refresh token |

6. **Commit, then respond.** In the replay case the service commits the revocation and the
   audit row *before* returning 401: an error response does not roll back the security
   action. If the commit fails, nothing is changed and the response is 500. If the lock
   is not obtained within 5 s, the response is 503 `service_unavailable` (with
   `Retry-After`) and nothing is changed.

**Guarantees:**
- **Two concurrent refreshes with the same token cannot both succeed.** The second request
  blocks in step 3 until the first commits, then sees `used_at` set in step 4 and takes
  the replay path. That revokes the family, which also invalidates the token the first
  request just issued.
- **Single-use holds even without the lock.** The conditional `UPDATE … WHERE used_at IS
  NULL` with its exactly-one-row check is a second guard.
- **Replay detection, family revocation and the audit row are atomic:** they are written
  in one transaction, so either all are recorded or none are.
- **No lost revocations.** A replay of an *older* token of the same family locks the same
  family row, so it cannot interleave with a concurrent rotation. Deactivating a user
  revokes their families through the same lock, so a refresh racing a deactivation either
  completes first (and its new token is then revoked) or sees the revocation.
- **No deadlocks.** A refresh holds only its one family lock and takes no other row lock.
  Bulk revocation of a user's families (deactivation, password reset) locks them in `id`
  order.

**Success is not audited.** Successful refreshes happen every 15 minutes per active session
and would flood the log. Login, logout, replay detection and revocations are audited.

### Lost refresh response

Refresh tokens stay **strictly single-use, with no grace period.** A grace period would need
your explicit approval and is not proposed.

| What happens | Effect |
|---|---|
| The backend rotates successfully, but the browser never processes the response (connection dropped, tab closed mid-request). The cookie still holds the old token, and the next refresh presents it. | Classified as a **replay**: the family is revoked, an `auth.refresh_reuse_detected` audit event is written, and the response is 401. The frontend clears its in-memory session and goes to `/login` with "Your session ended. Please sign in again." |
| The browser processes the `Set-Cookie` header but loses the response body. | The cookie already holds the new token, so the next refresh succeeds normally. |

- **Not distinguishable from theft.** The server cannot tell a lost response from a stolen
  token, so `auth.refresh_reuse_detected` is documented as meaning "possible token theft
  *or* a lost refresh response". The audit row records the client IP and User-Agent for
  triage.
- **The frontend reduces how often this happens:**
  - an in-flight refresh is never aborted (no `AbortSignal`, not cancelled on navigation
    or unmount);
  - refreshes are serialised within a tab (one shared promise) and across tabs (the Web
    Locks API, `navigator.locks.request("reorderly-auth-refresh", …)`), so two tabs never
    race with the same cookie;
  - a refresh that fails with a network error is **not retried automatically**; the next
    action that needs authentication makes at most one new attempt.

### Logout

`POST /auth/logout` needs no bearer token, so it works after the access token has expired,
and it is **idempotent**. Except when the `Origin` check fails, it **always** returns 204
and clears the cookie with a `Set-Cookie` that repeats the original attributes
(`reorderly_refresh=; Max-Age=0; Path=/api/v1/auth; HttpOnly; Secure; SameSite=Strict`).
A cookie is only deleted when the attributes match.

| Refresh cookie presented | Database change (under the family lock) | Audit | Response |
|---|---|---|---|
| Valid (unused token, active family) | family revoked (`logout`) | `auth.logout` | 204, cookie cleared |
| Already-used token, family still active | family revoked (`logout`) | `auth.logout` with `token_state: "used"` | 204, cookie cleared |
| Token in an expired family | none | none | 204, cookie cleared |
| Token in a revoked family | none | none | 204, cookie cleared |
| Unknown token | none | none | 204, cookie cleared |
| No cookie | none | none | 204, cookie cleared |
| Any, with a disallowed `Origin` | none | none | 403 `origin_not_allowed`, cookie untouched |

Revoking on a used token is deliberate: the user asked to end the session, and ending it
is always safe. The frontend clears its in-memory token and cached data and goes to
`/login` **whatever** the response, including a network error.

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

### Owner bootstrap and first login (A10)

**Prerequisites:**
1. The stack is running (`docker compose up`).
2. The database is reachable and at the latest migration (the backend applies migrations
   on start; `GET /api/v1/health/ready` returns 200).

The command checks both itself and exits without changes if either is unmet.

**Command:** `docker compose exec backend python -m app.modules.auth.cli create-owner
--email <email> --name "<full name>"`.
- The password is entered at an interactive prompt (twice). For scripted setups it is
  read from standard input with `--password-stdin`. It is never accepted as an argument,
  so it cannot appear in shell history or process lists.
- The same email normalisation and password rules as the API apply.

**Behaviour and exit codes:**

| Situation | Effect | Exit code |
|---|---|---|
| No active `OWNER` exists | Owner created; audit `auth.owner_bootstrapped` (no actor) | 0 |
| An active `OWNER` already exists | **No changes.** Prints "An active owner already exists; nothing to do." No existing account or password is touched | 0 |
| Invalid input (email format, empty name, password length, the two entries differ) | No changes | 1 |
| Database unreachable or not at the latest migration | No changes; prints what to run | 2 |

**Concurrency:** the check and the insert run in one transaction holding a PostgreSQL
transaction-level advisory lock (`pg_advisory_xact_lock`), so simultaneous runs cannot both
create an owner. There is no self-registration and no default account or password anywhere.

**First login:**
1. Open `http://localhost:5173`. Unauthenticated visitors are sent to `/login`.
2. Sign in with the owner's email and password. The app opens on Overview.
3. Create staff accounts under **Settings → Users**.

The login page shows static help pointing to the README's "First-time setup" section. No
public endpoint reveals whether an owner exists.

### Operator password recovery: `reset-password`

*Approved in principle by the project owner on 2026-12-21, with the safeguards below;
remains a proposed implementation detail until the final specification review.*

An emergency command for when a user, typically the only owner, cannot sign in. It is
**not** exposed through the API. Running it requires shell access to the backend
container, which already implies full control of the deployment.

**Command:** `docker compose exec backend python -m app.modules.auth.cli reset-password
--email <existing user's email>`

**Safeguards:**

| Requirement | How it is met |
|---|---|
| Explicit identification of an existing user | `--email` is required, with no default and no wildcard. It is normalised like logins. If no user has that email, the command exits 1 with no changes. It never falls back to "the owner" or to any other account. |
| Explicit confirmation before executing | The command prints the target account (name, email, role, active status), then asks the operator to **type the email address again** to confirm. Any mismatch, or an empty answer, aborts with exit 1 and no changes. In non-interactive mode (`--password-stdin`) there is no prompt, so confirmation must be given with `--confirm <same email>`; without it, or if it differs, the command exits 1. |
| Password only via prompt or standard input | Interactive: a hidden prompt, entered twice. Scripted: `--password-stdin`. There is no password option, so it cannot appear in shell history or process lists. The API's password rules apply (12–128 characters). |
| Revoke all sessions | In the same transaction, every non-revoked `refresh_token_families` row of the user is revoked with reason `password_reset`, taking the locks in `id` order. No session can be refreshed afterwards. An access token already issued stays valid until it expires (at most 15 minutes), because A8 re-checks the user's status and role, not sessions. |
| Record an audit event | `auth.operator_password_reset` (no actor, `entity_type=user`, `entity_id` = the user, `new_values {"via": "cli", "sessions_revoked": n}`), written in the same transaction. No password or hash is recorded. |
| Never create users, never create another owner, never change roles | The command only updates `password_hash` and `updated_at` and revokes sessions. It does not insert users, and it never writes `role`, `is_active`, `email` or `full_name`. An inactive account stays inactive; the command prints a warning that it was not reactivated. |

**Other behaviour:**
- **Atomic:** the update, revocations and audit row commit together; on any failure
  nothing changes.
- **Concurrency:** the user row is locked (`SELECT … FOR UPDATE`).
- **Lockout:** that email's failed-login records are cleared, so a rate limit does not
  block the user from signing in with the new password immediately.
- **Exit codes:**
  - 0: password reset;
  - 1: unknown user, invalid password, confirmation missing or mismatched, or aborted;
  - 2: database unreachable or not at the latest migration.

### User management

- Emails are trimmed and lower-cased; uniqueness is enforced on the normalised value.
- Owners create users, edit name and role, deactivate and reactivate users, and reset
  passwords. Deactivation and password reset revoke all of that user's sessions (families),
  taking each family lock in `id` order.
- **Last-owner protection:** an owner cannot deactivate or demote themselves, and no
  change may leave the store without an active owner. Both are checked inside the same
  transaction as the change, under a lock on the `users` rows involved.
- Users are never deleted. Deactivation is the only removal, matching A12.

### Audit (A11)

`audit_logs` rows are written in the **same transaction** as the change they describe,
and the application never updates or deletes them. Passwords, password hashes and tokens
are never recorded. Authentication events record the client IP and User-Agent in
`new_values`.

| Area | Actions |
|---|---|
| Authentication | `auth.login_succeeded`, `auth.login_failed`, `auth.login_rate_limited`, `auth.logout`, `auth.refresh_reuse_detected`, `auth.owner_bootstrapped`, `auth.operator_password_reset` |
| User management | `user.created`, `user.updated` (name/role), `user.deactivated`, `user.reactivated`, `user.password_reset` |
| Catalogue | `category.created`, `category.updated`, `product.created`, `product.updated`, `product.deactivated`, `product.reactivated` |

Updates store only the changed fields in `old_values`/`new_values`. A request that changes
nothing (for example deactivating an already inactive product) writes no audit row.

### Permission matrix (backend-enforced)

| Capability | OWNER | INVENTORY_STAFF |
|---|:-:|:-:|
| Log in, refresh, log out, view own profile | ✅ | ✅ |
| POS checkout (Phase 4) | ✅ | ✅ |
| List/search/view products and categories | ✅ | ✅ |
| Create/edit/deactivate/reactivate products | ✅ | ❌ |
| Create/edit categories and expiry warning windows | ✅ | ❌ |
| Manage users | ✅ | ❌ |
| Read store settings via `GET /settings/store` (timezone, currency, locale) | ✅ | ✅ |
| Use the Settings management interface (`/settings`: Users, Categories, Store) | ✅ | ❌ |
| Change store timezone or currency | — | — |
| Approve batch overrides (Phase 4) | ✅ | ❌ |

**Store settings versus the Settings interface:**
- `GET /settings/store` is a **read-only API** that every page needs to format times and
  money, so both roles can call it. It exposes no secrets.
- The **Settings interface** is an owner-only page for user, category and store
  management.
- Timezone and currency are **deployment configuration** (ADR 0007). No API changes them in
  Phase 2; the Store section only displays them.
- If staff open `/settings` directly, they see a "You don't have access to this page"
  screen and no owner-only API is called. The backend would reject those calls with 403
  anyway.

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
- New tables beyond the SRS entity list: `refresh_token_families`, `refresh_tokens` and
  `login_attempts`.
- An access token stays usable for at most 15 minutes after logout. Because every
  request re-checks the user in the database (A8), deactivation and role changes take
  effect immediately.
- With strictly single-use refresh tokens and no grace period, a lost refresh response ends
  the session and the user must sign in again. This is the accepted security trade-off.
- Recovery from a lost owner password needs shell access to the backend container
  (`reset-password`). There is deliberately no remote recovery path in Phase 2.
