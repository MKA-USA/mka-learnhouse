"""MKA fork: merge the upstream 2.0.0 alembic head with the MKA head

Revision ID: mka_20261216_merge_200
Revises: mka_20261115_merge_145, a7w5m1k2t3p4
Create Date: 2026-12-16

Upstream 2.0.0 added many migrations ending at ``a7w5m1k2t3p4`` while the fork head is
``mka_20261115_merge_145``. This revision joins them into a single head so ``alembic upgrade head``
keeps working. It changes no schema. Downgrading it only splits the heads again.
"""
from collections.abc import Sequence

revision: str = "mka_20261216_merge_200"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: str | Sequence[str] | None = (
    "mka_20261115_merge_145",
    "a7w5m1k2t3p4",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
