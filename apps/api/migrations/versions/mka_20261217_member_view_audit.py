"""MKA fork: member roster view audit table

Revision ID: mka_20261217_view_audit
Revises: mka_20261216_member_roster
Create Date: 2026-12-17

Idempotent (the API may have bootstrapped the table with ``SQLModel.metadata.create_all``). Names must stay identical
to ``MkaMemberViewAudit`` in ``src/db/mka_member.py``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "mka_20261217_view_audit"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: Union[str, None] = "mka_20261216_member_roster"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "mka_member_view_audit"
INDEX = "ix_mka_member_view_audit_org_created"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
            sa.Column("actor_user_id", sa.Integer(), nullable=True),
            sa.Column("action", sa.String(), nullable=False),
            sa.Column("scope", sa.String(), nullable=False),
            sa.Column("filters", sa.String(), nullable=True),
            sa.Column("tier", sa.String(), nullable=False),
            sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        inspector = sa.inspect(op.get_bind())
    if INDEX not in {ix["name"] for ix in inspector.get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["org_id", "created_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return
    if INDEX in {ix["name"] for ix in inspector.get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
