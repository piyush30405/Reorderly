# Architecture Decision Records

Significant technical decisions for Reorderly, recorded as required by CLAUDE.md
section 2 ("Document significant architectural decisions").

These records **do not change requirements**. `CLAUDE.md` and `docs/SRS.md` remain the
source of truth for business rules and scope; an ADR only records *how* a requirement is
implemented, or a technical choice the requirements leave open.

| ADR | Title | Status | Phase |
|---|---|---|---|
| [0001](0001-modular-monolith.md) | Modular monolith architecture and code layout | Accepted | 1 |
| [0002](0002-runtime-and-tooling.md) | Runtime versions, package managers and added dependencies | Accepted | 1 |
| [0003](0003-database-access-and-migrations.md) | Database access (async SQLAlchemy + psycopg 3) and migrations | Accepted | 1 |
| [0004](0004-testing-strategy.md) | Testing strategy: real PostgreSQL for backend integration tests | Accepted | 1 |
| [0005](0005-api-conventions-and-health-checks.md) | API conventions, error envelope and health checks | Accepted | 1 |
| [0006](0006-authentication-and-rbac.md) | Authentication, sessions and role-based access control | Decisions accepted; implementation proposed | 2 |
| [0007](0007-store-timezone-and-currency.md) | Store timezone (Asia/Kolkata) and currency (INR) | Decisions accepted; implementation proposed | 2 |
| [0008](0008-units-and-quantities.md) | Units of measure and quantity precision | Decisions accepted; implementation proposed | 2 |

From Phase 2 onwards, each ADR keeps the project owner's **accepted decisions** (section A)
separate from the **proposed implementation** (section B). The Phase 2 implementation is
specified in [docs/specs/phase-2-specification.md](../specs/phase-2-specification.md).

## Format

Each record states its context, the decision, and its consequences. A decision is changed
by writing a new ADR that supersedes the old one, never by editing history.
