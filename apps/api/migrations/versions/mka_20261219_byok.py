"""MKA fork: bring-your-own AI key tables

Revision ID: mka_20261219_byok
Revises: mka_20261218_goals
Create Date: 2026-12-19

Idempotent (the API may have bootstrapped the tables with ``SQLModel.metadata.create_all``). Names must stay identical
to ``src/db/mka_byok.py``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "mka_20261219_byok"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: Union[str, None] = "mka_20261218_goals"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("mka_user_ai_key"):
        op.create_table(
            "mka_user_ai_key",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("model", sa.String(), nullable=True),
            sa.Column("key_ciphertext", sa.Text(), nullable=False),
            sa.Column("key_last4", sa.String(4), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("last_verified_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.String(40), nullable=True),
        )
        op.create_index("uq_mka_user_ai_key_user", "mka_user_ai_key", ["user_id"], unique=True)
    if not insp.has_table("mka_user_ai_key_epoch"):
        op.create_table(
            "mka_user_ai_key_epoch",
            sa.Column(
                "user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"),
                primary_key=True, autoincrement=False,
            ),
            sa.Column("epoch", sa.Integer(), nullable=False),
        )
    if not insp.has_table("mka_user_ai_key_audit"):
        op.create_table(
            "mka_user_ai_key_audit",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("actor_user_id", sa.Integer(), nullable=True),
            sa.Column("action", sa.String(), nullable=False),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("key_last4", sa.String(4), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mka_user_ai_key_audit_user", "mka_user_ai_key_audit", ["user_id"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in ("mka_user_ai_key_audit", "mka_user_ai_key_epoch", "mka_user_ai_key"):
        if insp.has_table(table):
            op.drop_table(table)
