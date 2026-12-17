"""MKA fork: merge the upstream head m7c9o1r3g5s2 with the MKA member roster head

Revision ID: mka_20261217_merge_sync
Revises: mka_20261216_member_roster, m7c9o1r3g5s2
Create Date: 2026-12-17

The 2026-12-17 manual upstream sync brought in ``r3p0b1k5m8c2`` (content reports and user
blocks) and ``m7c9o1r3g5s2`` (MCP grant orgs), while the fork head is
``mka_20261216_member_roster``. This revision joins them into a single head so
``alembic upgrade head`` keeps working. It changes no schema. Downgrading it only splits the
heads again.
"""
from collections.abc import Sequence

revision: str = "mka_20261217_merge_sync"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: str | Sequence[str] | None = (
    "mka_20261216_member_roster",
    "m7c9o1r3g5s2",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
