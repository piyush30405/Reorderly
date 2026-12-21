"""Baseline: empty schema.

Phase 1 intentionally creates no business tables. This revision gives the migration
history a fixed root, so readiness checks can verify the schema is at head and the first
business migration (Phase 2) has a parent.

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
