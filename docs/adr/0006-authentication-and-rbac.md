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
  `Path=/api/v1/auth`, no `Domain` (so it belongs to the exact host only). Whether a
  `Secure` cookie works on plain `http://localhost` depends on the browser: see "Browser
  support for local development".
- **CSRF:** only `/auth/refresh` and `/auth/logout` read the cookie. They require
  `SameSite=Strict` and an `Origin` header listed in `CORS_ORIGINS`; other origins get 403
  `origin_not_allowed` and nothing is changed. Every other endpoint authenticates with the
  bearer header, which browsers never attach automatically.

### Browser support for local development

The cookie is always `Secure`. Over HTTPS that works everywhere. On plain
`http://localhost`, browsers differ:

| Browser | `Secure` cookie on `http://localhost` | Basis |
|---|---|---|
| Chromium | Works: set, sent back and cleared | **Tested** on Chromium 156 |
| Firefox | Expected to work | MDN documents a localhost exception. **Not tested** in this project |
| Safari | **Not supported** | MDN's compatibility data says Safari does not send `Secure` cookies to `http://localhost` (WebKit bug 281149). Not tested in this project |

- **Supported for local development:** Chromium-based browsers. Use exactly
  `http://localhost:5173`: other hostnames are not in `CORS_ORIGINS`, so refresh and logout
  would be refused.
- **What Safari would show:** sign-in appears to work, because the access token is in the
  response body. The refresh cookie is never sent back, so the session ends on reload or when
  the access token expires.
- **Alternatives:** serve the app over HTTPS locally, or set `REFRESH_COOKIE_SECURE=false`
  on a development machine. Neither has been tested with Safari.
- **Safeguard:** the application refuses to start with `REFRESH_COOKIE_SECURE=false` when
  `ENVIRONMENT=production`, so decision A4 cannot be switched off there.

### Lock strategy

One fixed order applies to every transaction that touches users, sessions or the catalogue.
Each uses READ COMMITTED isolation and `SET LOCAL lock_timeout = '5s'`.

| Order | Lock | Mode |
|---|---|---|
| 1 | Owner lock: transaction-level advisory lock `(1, 0)` | **Shared** for every owner-only change; **exclusive** when the change could alter anyone's role, status or the number of owners |
| 2 | The target user's row | `FOR NO KEY UPDATE`. If a transaction ever needs several user rows, it locks them in `id` order |
| 3 | Session rows (`refresh_token_families`) | `FOR UPDATE`, in `id` order |
| 4 | The product or category row, for catalogue changes | `FOR UPDATE` |
| 5 | Inserts and updates, including the audit row | – |

| Operation | 1. Owner lock | 2. User row | 3. Sessions |
|---|---|---|---|
| Login (session transaction) | – | own row | inserts a new one |
| Refresh, replay, logout | – | – | the one session |
| Create staff | shared | – | – |
| Create owner through the API | exclusive | – | – |
| Edit only a name | shared | target | – |
| Change role; reactivate | exclusive | target | – |
| Deactivate | exclusive | target | all of the target's |
| Password reset through the API | shared | target | all of the target's |
| Product and category changes | shared | – | – |
| `create-owner` (CLI) | exclusive | – | – |
| `reset-password` (CLI) | – (no caller to check) | target | all of the target's |

**Rules:**
- The mode of lock 1 is chosen **once**, from the request body, before anything is read. A
  transaction never upgrades from shared to exclusive: two doing so would deadlock.
- New passwords are hashed **before** taking lock 1, so slow Argon2id work never holds up other
  owners.
- The login-attempt lock (see "Login rate limiting") belongs to a separate short transaction
  that takes none of the locks above.

**Why `FOR NO KEY UPDATE`, never `FOR UPDATE`, on `users`.** Step 5 takes a lock that is easy
to miss. `audit_logs.user_id` and `refresh_token_families.user_id` are foreign keys, so
inserting into either table makes PostgreSQL lock the referenced `users` row with
`FOR KEY SHARE`, to be sure the key does not disappear:

| Lock already held on the `users` row | Can another transaction take `FOR KEY SHARE`? |
|---|---|
| `FOR UPDATE` | **No.** It waits, because `FOR UPDATE` reserves the right to delete the row or change its key |
| `FOR NO KEY UPDATE` | **Yes.** This mode promises not to change the key, so foreign-key checks proceed |

With `FOR UPDATE`, a replay (holding the session, needing `KEY SHARE` on the user for its
audit row) and a deactivation (holding the user, needing the session) wait for each other, and
PostgreSQL aborts one of them. `FOR NO KEY UPDATE` removes one side of the cycle. It still
conflicts with itself, so two changes to the same user remain serialised.

**Conditions this relies on:**
- No code takes `FOR UPDATE` on `users`, deletes users, or updates `users.id`.
- **Changing `users.email` would bring the conflict back.** PostgreSQL uses the stronger lock
  for any column with a unique index that a foreign key could reference, and `email` has one.
  No Phase 2 operation changes an email. Adding one later means revisiting this section.

**Lock not obtained in 5 s:** no data is changed; the API returns 503
`service_unavailable` with `Retry-After`, and CLI commands exit with code 2.

### Evidence for the locking design

These are **design prototypes**: throwaway scripts running this SQL on PostgreSQL 17.12, using
the tables from migration `0002`. They simulate password hashing and involve no HTTP, CLI or
browser. They do not replace the tests in the specification, **none of which exist yet**.

**What was compared.** Revision 3 said only "a lock on the `users` rows involved" for
deactivation, without naming a lock mode. The "earlier design" results below assume
`FOR UPDATE` and a lock on the target user only.

| Scenario | Design tested | Result | First tested for |
|---|---|---|---|
| Replay racing a deactivation | Earlier design (assumed `FOR UPDATE`) | deadlock; the replay's revocation and audit row lost | Revision 4 |
| | Revision 4 | both commit, both audit rows present | Revision 4 |
| Replay, login and owner changes, 16 clients, 15 s | Earlier design (assumed `FOR UPDATE`) | 38 deadlocks | Revision 4 |
| | Revision 4 | 0 deadlocks | Revision 4 |
| Two owners demoting each other | Lock on the target user only | 0 owners left | Revision 4 |
| | Exclusive owner lock and re-check | 1 owner left; responses 200 and 403 | Revision 4; repeated for revision 5 |
| Old-password login racing a reset | `FOR NO KEY UPDATE`, login takes no user lock (an intermediate step, never a published revision) | 1 usable session survives | Revision 4 |
| | Login locks and re-checks | 0 survive | Revision 4; both orders for revision 5 |
| Two correct logins, outdated hash | Revision 4 rule (reject if the hash changed) | one of the two fails, 40 of 40 runs | Revision 5 |
| | Revision 5 rule (verify again) | both succeed, 40 of 40 | Revision 5 |
| Owner demoted while creating staff | Re-check without holding the owner lock | staff created after the demotion, 33 of 40 | Revision 5 |
| | Shared owner lock | 0 of 40 | Revision 5 |
| 20 simultaneous wrong passwords | Check, verify, then record | all 20 verified | Revision 5 |
| | Reserve, then verify | exactly 5 verified, 15 refused | Revision 5 |
| All operations mixed, 16 workers, 14 s | Revision 5 | 2,547 operations, 0 deadlocks, never fewer than 1 active owner | Revision 5 |

### Refresh: transaction and locking (A9)

Refresh, replay revocation and logout start at lock 3 of the lock order: they lock the
**session's family row before reading the token's state** and take no explicit lock on
`users`. All changes to one session are therefore serialised.
`POST /auth/refresh` runs in **one database transaction**
(PostgreSQL's default READ COMMITTED isolation, with `SET LOCAL lock_timeout = '5s'`):

1. Check `Origin`. Read the cookie; if it is missing, return 401 `refresh_token_missing`.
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
   action. If the lock is not obtained within 5 s, the response is 503 `service_unavailable`
   (with `Retry-After`) and nothing is changed. A failed commit returns **500, never 503**: if
   the connection is lost during the commit, the outcome is unknown. A 503 from this endpoint
   therefore always means the token was not consumed.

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
- **No lock cycle with user changes.** A refresh explicitly locks only its family row, but
  writing a replay or logout audit row also takes an implicit `FOR KEY SHARE` lock on the
  user. "Lock strategy" keeps that compatible with deactivation and password reset, which
  lock the user first and then the user's families in `id` order.

**Success is not audited.** Successful refreshes happen every 15 minutes per active session
and would flood the log. Login, logout, replay detection and revocations are audited.

### Refresh responses and the cookie

| Token presented | Response | Cookie | Reason written to the server log | Database and audit |
|---|---|---|---|---|
| None | 401 `refresh_token_missing` | cleared (nothing to clear) | – | none |
| Not recognised | 401 `invalid_refresh_token` | cleared | `unknown` | none |
| Session expired | 401 `invalid_refresh_token` | cleared | `expired` | none |
| Session revoked | 401 `invalid_refresh_token` | cleared | `revoked` | none |
| User inactive | 401 `invalid_refresh_token` | cleared | `user_inactive` | session revoked |
| Already used (replay) | 401 `invalid_refresh_token` | cleared | `replayed` | session revoked, `auth.refresh_reuse_detected` |
| Valid | 200 | replaced | – | rotated |
| Any, disallowed `Origin` | 403 `origin_not_allowed` | **untouched** | – | none |
| Any, lock not obtained | 503 `service_unavailable` | **untouched** | – | none |
| Any, unexpected error | 500 `internal_error` | **untouched** | error | unknown if the commit was interrupted |

- **The rule:** the cookie is cleared on every 401, because each means this cookie can never work
  again. It is never touched on 403, 503 or 500.
- **Two public codes, not six.** `refresh_token_missing` lets the login page tell "never signed
  in" from "your session ended". The other cases share one code, so someone holding a stolen
  token does not learn whether it expired, was revoked or was detected. The exact reason goes to
  the server log, without the token.
- **A late 401 must not delete a newer cookie.** If one tab signs in while another tab's refresh
  is failing, the failing response could arrive last and clear the new cookie. The frontend
  therefore runs login, refresh and logout, the three requests that write the cookie, under the
  same cross-tab lock.

**Frontend behaviour:**

| Refresh result | What the frontend does |
|---|---|
| 200 | Continues with the new access token |
| 401 | The session is confirmed over: clears its state and goes to `/login`. It shows "Your session ended. Please sign in again." unless the code is `refresh_token_missing` |
| 503 with the API's own `service_unavailable` error body | **Stays signed in.** Waits for `Retry-After` (at most 5 s) and retries, at most twice. This is safe, because the token was not consumed |
| Still 503 after two retries | **Stays signed in.** The action fails with "The server is busy. Please try again.", and the next action tries again. At startup, a "Can't reach the server" screen with a Retry button is shown instead of `/login` |
| 500, a network error, or a 503 without that error body (for example from a proxy) | **Stays signed in**, but does not retry automatically, because the token may have been consumed. The next action makes one new attempt |

### Lost refresh response

Refresh tokens stay **strictly single-use, with no grace period.** A grace period would need
your explicit approval and is not proposed.

| What happens | Effect |
|---|---|
| The backend rotates successfully, but the browser never processes the response (connection dropped, tab closed mid-request). The cookie still holds the old token, and the next refresh presents it. | Classified as a **replay**: the family is revoked, an `auth.refresh_reuse_detected` audit event is written, and the response is 401. The frontend clears its in-memory session and goes to `/login` with "Your session ended. Please sign in again." |
| The browser processes the `Set-Cookie` header but loses the response body. | The cookie already holds the new token, so the next refresh succeeds normally. |

- **Not distinguishable from theft.** The server cannot tell a lost response from a stolen
  token, so `auth.refresh_reuse_detected` is documented as meaning "possible token theft
  *or* a lost refresh response". For triage, the audit row records the client IP address
  only. Like every authentication audit event, it never stores the raw User-Agent header,
  in the audit metadata or in the logs (see "Audit (A11)").
- **The frontend reduces how often this happens:**
  - an in-flight refresh is never aborted (no `AbortSignal`, not cancelled on navigation
    or unmount);
  - refreshes are serialised within a tab (one shared promise) and across tabs (the Web
    Locks API, `navigator.locks.request("reorderly-auth-refresh", …)`), so two tabs never
    race with the same cookie;
  - a refresh that fails with a network error or a 500 is **not retried automatically**; the
    next action that needs authentication makes at most one new attempt. Only the API's own 503
    is retried, because it guarantees the token was not consumed.

### Logout

`POST /auth/logout` needs no bearer token, so it works after the access token has expired,
and it is **idempotent**. Except when the `Origin` check fails, it **always** clears the
cookie, and it returns 204 unless a lock times out. The `Set-Cookie` repeats the original
attributes
(`reorderly_refresh=; Max-Age=0; Path=/api/v1/auth; HttpOnly; Secure; SameSite=Strict`).

**What makes the browser delete it:** a browser identifies a cookie by its **name, domain and
path** (RFC 6265, section 5.3), and `Max-Age=0` expires the one that matches. The response must
therefore repeat the name and `Path` and, like the original, omit `Domain`. `HttpOnly`,
`Secure` and `SameSite` are not part of that identity, but they are repeated anyway:
- one helper can then write both headers, so they cannot drift apart;
- newer browser rules stop a response from an insecure origin replacing a `Secure` cookie
  unless the new one is `Secure` too.

Tested on Chromium 156: this response clears the cookie, a response without `HttpOnly` and
`SameSite` also clears it, and one with a different `Path` does **not**.

| Refresh cookie presented | Database change (under the family lock) | Audit | Response |
|---|---|---|---|
| Valid (unused token, active family) | family revoked (`logout`) | `auth.logout` | 204, cookie cleared |
| Already-used token, family still active | family revoked (`logout`) | `auth.logout` with `token_state: "used"` | 204, cookie cleared |
| Token in an expired family | none | none | 204, cookie cleared |
| Token in a revoked family | none | none | 204, cookie cleared |
| Unknown token | none | none | 204, cookie cleared |
| No cookie | none | none | 204, cookie cleared |
| Any, with a disallowed `Origin` | none | none | 403 `origin_not_allowed`, cookie untouched |
| Any, but the family lock is not obtained in 5 s | none | none | 503 `service_unavailable`, **cookie still cleared** |

In the last case the browser is signed out, but **server-side revocation is not guaranteed**: a
copy of the token held elsewhere keeps working until the session expires, at most 7 days after
login. The frontend treats only 204 as a confirmed logout. On 503 or a network error it still
signs out locally, and shows "You're signed out on this device, but the server could not confirm
it."; an owner can end the session for certain with a password reset.

Revoking on a used token is deliberate: the user asked to end the session, and ending it
is always safe. The frontend clears its in-memory token and cached data and goes to
`/login` **whatever** the response, including a network error.

### Passwords

- `argon2-cffi` `PasswordHasher` (Argon2id) with the library's RFC 9106 defaults. Hashes
  are upgraded on successful login when parameters change (`check_needs_rehash`; see "Login
  sequence").
- Length 12–128 characters; no composition rules (NIST SP 800-63B).
- **No user enumeration:** an unknown email, a wrong password and an inactive account all
  return the same 401 `invalid_credentials`. A dummy hash is verified when the email is
  unknown, so timing does not reveal which case occurred.

### Login sequence

1. **Reserve an attempt** (see "Login rate limiting"). If the limit is reached, return 429.
2. **Read the user's password hash** (`H1`) in a short read, then **verify the password with no
   transaction open**. If it is correct and outdated, also compute the upgraded hash now.
3. **Open a short transaction** and lock the user row `FOR NO KEY UPDATE`. Read `password_hash`
   (`H2`) and `is_active` again.
4. **Decide, under the lock:**

   | After the lock | Action |
   |---|---|
   | User inactive | end the transaction; failed login (401) |
   | `H2` equals the verified hash | store the upgraded hash if there is one, then step 5 in this transaction |
   | `H2` differs from the verified hash | end the transaction, which releases the lock, writing nothing. **Verify the password against `H2` with no transaction open.** If it does not match, failed login (401). If it matches, `H2` becomes the verified hash (with a new upgraded hash if it is outdated) and step 3 runs again |

5. Create the session, clear the failed attempts, write the audit row, and commit. The access
   token is issued only after this commit.

**Bounded retries.** Step 3 runs at most 3 times (`MAX_LOCK_ROUNDS`). If the hash has changed
again by the third locked read, login stops with 503 `service_unavailable` and `Retry-After`. It
commits nothing, issues no token and writes no audit row, and the reservation stays counted like
any interrupted attempt. Each change needs a concurrent password write, so even a second round is
rare.

**Why verify again.** A changed hash has two innocent-looking causes. A second correct login may
have just upgraded it (same password, so both must succeed), or the password was just reset (the
old one must fail). Only checking the password against the new hash tells them apart.

**Why Argon2id never runs inside a transaction or under the lock.** Argon2id is deliberately slow
and memory-hard. A check made while the row is locked would hold that lock, and the database
connection, for the whole computation, so other changes to the same user would queue behind it.
The design keeps every locked transaction short. Login is accepted only in a locked transaction
that re-reads the hash and status and finds both unchanged, so a reset or deactivation committed
at any point between the checks is always seen: an old password cannot get past a password reset.

**Alternatives considered:**
- rejecting whenever the hash changed (revision 4) fails one of two correct logins;
- never locking lets an old password survive a reset;
- holding the lock throughout makes every login for a user wait for the slow hashing of the
  others;
- verifying the new hash while the row is locked (revision 5 as first approved) holds the lock
  during an Argon2id check;
- retrying without a limit could keep a login looping for as long as the hash keeps changing.

**Trade-off:** in the rare case of a changed hash, the login takes one more Argon2id check and one
more short locked transaction.

### Login rate limiting (SRS section 15)

- PostgreSQL-backed (no Redis): attempts are recorded in `login_attempts`
  (normalised email, client IP, time, and `failed_at`).
- **5 failed attempts for the same email and IP within 15 minutes → 429
  `rate_limited`** with a `Retry-After` header. Checked before verifying the password, so a
  locked-out caller cannot keep testing passwords. A successful login deletes that
  email-and-IP's failures; rows older than the window are deleted as new failures are
  recorded, skipping rows another transaction holds.

**Simultaneous attempts cannot get past the limit.** Checking first and recording the failure
afterwards leaves a gap while the password is being verified: in a prototype, 20 simultaneous
wrong passwords were all verified. So each attempt is **reserved before** the password is checked:

```sql
-- Transaction 1: reserve. No password work happens while it is open.
SELECT pg_advisory_xact_lock(2, hashtext(:email || '|' || :ip));
SELECT count(*), min(attempted_at) FROM login_attempts
 WHERE email = :email AND ip_address = :ip
   AND attempted_at > now() - interval '15 minutes';       -- failed AND in-progress attempts
-- 5 or more: write auth.login_rate_limited, commit, return 429.
INSERT INTO login_attempts (email, ip_address) VALUES (:email, :ip) RETURNING id;
COMMIT;                                                     -- failed_at is NULL: in progress

-- Wrong password:
UPDATE login_attempts SET failed_at = now() WHERE id = :attempt_id;   -- plus auth.login_failed

-- Correct password, inside the session transaction:
DELETE FROM login_attempts
 WHERE id = :attempt_id
    OR (email = :email AND ip_address = :ip AND failed_at IS NOT NULL);
```

- **In-progress attempts count** and are not removed by someone else's success, so exactly five
  wrong passwords can be tested per window, however many arrive together.
- **A crash counts against the user.** An attempt interrupted between the two steps stays counted
  until the window passes. That is the safe direction.
- **Trade-off:** correct logins also hold a place while in progress. Six simultaneous correct
  logins for one email and IP give five successes and one 429, and after four failures only one
  of two simultaneous correct logins gets through. A retry moments later succeeds.
- **Alternatives considered:** holding the lock during verification also works, but it keeps a
  database connection busy for the whole hashing time, so a flood of attempts could exhaust the
  connection pool. An in-memory counter is lost on restart and not shared between processes.

**In development, all browsers share one IP.** Requests reach the backend through the Vite
proxy, so the backend sees the frontend container's address for every browser. Requests sent
straight to port 8000 all show the Docker gateway's address. Consequences:
- the limit is in effect **per email**, not per email and device;
- anyone who can open the login page and knows an email can **lock that account out for 15
  minutes** with five wrong passwords, and can repeat it. The ports are bound to `127.0.0.1`,
  so in development that means someone using the same machine;
- a lockout ends when the window passes, or when the password is reset by an owner or an
  operator;
- the IP in audit rows cannot tell devices apart.

This is accepted for development. The thresholds are unchanged.

**Proxy headers are always set explicitly.** Uvicorn (0.58.0) trusts `X-Forwarded-For` from
loopback **by default**, and the `FORWARDED_ALLOW_IPS` environment variable can widen that. So
every start command states its choice:

| Environment | Uvicorn options | Client IP used |
|---|---|---|
| Phase 2 (development, and the current runtime image) | `--no-proxy-headers` | The direct peer. `X-Forwarded-For` is ignored, even with `FORWARDED_ALLOW_IPS=*` set |
| Production (Phase 9) | `--proxy-headers --forwarded-allow-ips=<proxy address or its private network>` | The address reported by the trusted proxy |

**Requirements for a trustworthy client IP in production** (implemented and tested in Phase 9):
1. The backend port is not published. Only the reverse proxy can reach it.
2. The proxy **overwrites** `X-Forwarded-For` with the address it sees, discarding whatever the
   client sent.
3. `--forwarded-allow-ips` names exactly that proxy, or a network only it is on. It is
   **never `*`**: with `*`, Uvicorn takes the leftmost entry, which the client controls.
4. If a load balancer or CDN sits in front, it is listed as trusted too. Uvicorn uses the
   rightmost address it does not trust.
5. A deployment check sends a forged `X-Forwarded-For` and confirms it is not recorded.

If the trusted address is misconfigured, the header is ignored and users fall back to sharing
the proxy's IP. The limiter becomes stricter, not bypassable.

**Limits of this design:** people behind one office or mobile network share an IP but are still
limited separately by email. An attacker with many IPs gets five attempts from each.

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
| No active owner, but the email belongs to a **staff member** (active or not) | **No changes.** "This email belongs to an existing account. create-owner never changes existing accounts; use another email." | 1 |
| No active owner, and the email belongs to an **inactive owner** | **No changes.** Same message. Create the owner with another email, then reactivate the old account in the app | 1 |
| Invalid input (missing or unknown option, email format, empty name, password length, the two entries differ) | No changes | 1 |
| Database unreachable, not at the latest migration, or the lock not obtained in 5 s | No changes; prints what to do | 2 |

**It never modifies an existing account**, in any case. Promoting a staff member or reactivating
an owner from this command was considered and rejected: a mistyped email would silently give
someone owner rights, which A10 rules out.

**Order of checks:** options, then database readiness, then "does an active owner exist?", and
only then the password prompt. A repeated scripted run therefore exits 0 without needing a
password. The last check is repeated under the lock. An active owner always means exit 0, even if
that owner has the email that was given. Option errors must be mapped to exit code 1, because
Python's `argparse` uses 2 by default and 2 means "database not ready" here.

**Concurrency:** the check and the insert run in one transaction holding the **owner lock
exclusively**, the same lock every owner-only change uses (see "Lock strategy"). Simultaneous runs cannot both create an owner,
and a run cannot act on an owner count that a concurrent reactivation is about to change. There
is no self-registration and no default account or password anywhere.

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
- **Concurrency:** the user row is locked with `FOR NO KEY UPDATE`, then the sessions, in the
  order set out in "Lock strategy". A login racing the reset with the old password cannot
  leave a session behind.
- **Lockout:** that email's failed-login records are cleared for every IP, so a rate limit does
  not block the user from signing in with the new password immediately. Attempts still in
  progress stay counted. An owner's password reset through the API does exactly the same.
- **Exit codes:**
  - 0: password reset;
  - 1: unknown user, invalid password, confirmation missing or mismatched, or aborted;
  - 2: database unreachable, not at the latest migration, or a lock not obtained in 5 s.

### User management

- Emails are trimmed and lower-cased; uniqueness is enforced on the normalised value.
- Owners create users, edit name and role, deactivate and reactivate users, and reset
  passwords. Deactivation and password reset revoke all of that user's sessions (families),
  taking each family lock in `id` order.
- Users are never deleted. Deactivation is the only removal, matching A12.

**Password reset by an owner** has the same effects as the operator command, through the same
service function: it sets the password, revokes all of the user's sessions, clears that email's
failed-login records for every IP, and writes an audit row (`user.password_reset`, with the owner
as actor). Leaving the lockout in place was considered and rejected: the user would be told their
new password works and then be refused. The trade-off is that whoever caused the lockout gets
five new attempts, against the new password.

**Every owner-only change re-checks the caller inside its own transaction.** Request
authentication (A8) happens before the change starts, so an owner could be demoted or deactivated
in between. Each owner-only change therefore:
1. takes the owner lock, shared or exclusive as listed in "Lock strategy";
2. reads the caller's role and status **fresh from the database**, not from an object loaded
   earlier in the request;
3. continues only if the caller is an active `OWNER`, and keeps the lock until it commits.

| Caller at step 2 | Response |
|---|---|
| Active `OWNER` | continues |
| Active, but no longer `OWNER` | 403 `forbidden`, nothing changes |
| Inactive | 401 `unauthorized`, nothing changes |

An inactive caller gets **401** because their sign-in is no longer valid at all, which is what
every other protected request already returns under A8. 403 means "signed in, but not allowed".

**Why the lock is held.** Removing owner rights needs the lock exclusively, so it waits for
changes already in progress and blocks new ones. The change and the demotion therefore have a
definite order: either the change commits first, or it sees the demotion and is refused.
- **This covers** creating staff and owners, name edits, role changes, deactivation,
  reactivation, password resets, and product and category changes.
- **No lock on the caller's own row is needed**, because role and status can only change under
  the exclusive lock. There is no order to manage between the caller's row and the target's.
- **Alternatives considered:** locking both user rows in `id` order also works, but every
  operation must then get the order right, and it does not cover users who do not exist yet. One
  exclusive lock for everything is simpler, but it makes all catalogue edits wait in line.

**Last-owner protection.** Once the first owner exists, every committed state has at least one
active `OWNER`, and an owner cannot deactivate or demote themselves. Locking only the user being
changed does not protect this: two owners demoting each other lock *different* rows and both
commit. Locking all current owners is not enough either, because a user being created, promoted
or reactivated is not among them yet. The exclusive owner lock covers `create-owner`,
`POST /users` with role `OWNER`, and any `PATCH /users/{id}` containing `role` or `is_active`,
whoever the target is.

```sql
-- Every PATCH containing role or is_active, in one transaction:
SET LOCAL lock_timeout = '5s';
SELECT pg_advisory_xact_lock(1, 0);                       -- 1. exclusive; released at commit
SELECT role, is_active FROM users WHERE id = :actor_id;   -- 2. re-check the caller
SELECT id, role, is_active FROM users                     -- 3. lock the user being changed
 WHERE id = :target_id FOR NO KEY UPDATE;
SELECT count(*) FROM users                                -- 4. who would remain?
 WHERE role = 'OWNER' AND is_active AND id <> :target_id;

-- 5. ONLY when is_active changes from true to false:
SELECT id FROM refresh_token_families
 WHERE user_id = :target_id AND revoked_at IS NULL ORDER BY id FOR UPDATE;
UPDATE refresh_token_families SET revoked_at = now(), revoked_reason = 'user_inactive'
 WHERE user_id = :target_id AND revoked_at IS NULL;
-- End of the deactivation-only part. A role change does not end sessions: A8 applies the new
-- role on the user's next request.

UPDATE users SET role = :role, is_active = :is_active, updated_at = now()
 WHERE id = :target_id;
INSERT INTO audit_logs (…) VALUES (…);
COMMIT;
```

Other owner-only changes start with `SELECT pg_advisory_xact_lock_shared(1, 0)` and step 2, then
do their own work.

| Situation, checked in this order | Response |
|---|---|
| Nothing would actually change | 200, no audit row |
| The caller would demote or deactivate **themselves**, whether or not other owners exist | 409 `self_change_not_allowed` |
| Changing **someone else** would leave no active owner | 409 `last_owner` |

- **`last_owner` is a safety net.** The caller is a confirmed active owner and is not the target, so
  at least one owner always remains, and this response should not occur through the API. The count
  stays in case a later change weakens an earlier check.
- **The lock is a separate statement, taken first.** Under READ COMMITTED each statement sees
  what was committed before it started, so everything read after the lock is current.
- **Cost:** role and status changes run one at a time and briefly pause other owner-only changes.
  They are rare and take milliseconds.
- **Limit:** the guarantee covers the API and the CLI. Someone changing `users` with direct SQL
  bypasses the lock.

### Audit (A11)

`audit_logs` rows are written in the **same transaction** as the change they describe,
and the application never updates or deletes them. Passwords, password hashes and tokens
are never recorded. Authentication audit events record the client IP address only, in
`new_values`. Raw User-Agent headers must not be stored in authentication audit metadata
because they may contain passwords or other sensitive information. The header is not kept
in any other form either: not hashed, truncated or partly redacted, and not logged instead.
This applies to every authentication event, including `auth.refresh_reuse_detected` (M4).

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
