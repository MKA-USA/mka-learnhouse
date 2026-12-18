"""MKA fork: member roster tables (Salesforce Khuddam, claimable membership)

Revision ID: mka_20261216_member_roster
Revises: mka_20261216_merge_200
Create Date: 2026-12-16

Idempotent on purpose: the API bootstraps missing tables and indexes with
``SQLModel.metadata.create_all`` at startup, so this migration may find them
already present. Every create/drop is guarded by an inspector check. Table,
column and index names must stay identical to ``src/db/mka_member.py``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "mka_20261216_member_roster"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: Union[str, None] = "mka_20261216_merge_200"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def _org_fk() -> sa.Column:
    return sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False)


def _pk() -> sa.Column:
    return sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True)


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(), nullable=nullable)


# (table, columns factory, [(index name, columns, unique, partial-where or None)]); order = FK dependency order.
def _tables():
    return [
        (
            "mka_member",
            lambda: [
                _pk(),
                _org_fk(),
                sa.Column("sf_contact_id", sa.String(), nullable=False),
                sa.Column("amc_id", sa.String(), nullable=True),
                sa.Column("first_name", sa.String(), nullable=False, server_default=""),
                sa.Column("last_name", sa.String(), nullable=False, server_default=""),
                sa.Column("sf_email", sa.String(), nullable=True),
                sa.Column("majlis", sa.String(), nullable=False),
                sa.Column("region", sa.String(), nullable=False),
                sa.Column("halqa", sa.String(), nullable=True),
                sa.Column("tanzeem", sa.String(), nullable=False),
                sa.Column("sf_status", sa.String(), nullable=False),
                _ts("sf_last_modified", True),
                sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
                sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
                sa.Column("claim_epoch", sa.Integer(), nullable=False, server_default="0"),
                _ts("claimed_at", True),
                sa.Column("claim_method", sa.String(), nullable=True),
                sa.Column("link_status", sa.String(), nullable=True),
                _ts("provisional_until", True),
                sa.Column("owner_notice", sa.String(), nullable=True),  # NULL | required | sent (roster email owner notice)
                sa.Column("last_import_id", sa.Integer(), nullable=True),
                _ts("created_at"),
                _ts("updated_at"),
            ],
            [
                ("uq_mka_member_org_sf_contact", ["org_id", "sf_contact_id"], True, None),
                ("uq_mka_member_org_amc", ["org_id", "amc_id"], True, None),
                ("uq_mka_member_org_user", ["org_id", "user_id"], True, "user_id IS NOT NULL"),
                ("ix_mka_member_org_region", ["org_id", "region"], False, None),
                ("ix_mka_member_org_majlis", ["org_id", "majlis"], False, None),
                ("ix_mka_member_sf_email", ["sf_email"], False, None),
            ],
        ),
        (
            "mka_member_claim",
            lambda: [
                _pk(),
                _org_fk(),
                sa.Column("member_id", sa.Integer(), sa.ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False),
                sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
                sa.Column("source", sa.String(), nullable=False),
                sa.Column("status", sa.String(), nullable=False),
                sa.Column("reason", sa.String(), nullable=True),
                _ts("created_at"),
                sa.Column("decided_by", sa.Integer(), nullable=True),
                _ts("decided_at", True),
            ],
            [
                ("uq_mka_member_claim_member_user", ["member_id", "user_id"], True, None),
                ("ix_mka_member_claim_org_status", ["org_id", "status"], False, None),
                ("ix_mka_member_claim_user_id", ["user_id"], False, None),
            ],
        ),
        (
            "mka_member_claim_token",
            lambda: [
                sa.Column("jti", sa.String(), primary_key=True),
                sa.Column("member_id", sa.Integer(), sa.ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False),
                sa.Column("claim_epoch", sa.Integer(), nullable=False),
                sa.Column("issued_by", sa.Integer(), nullable=True),
                _ts("issued_at"),
                _ts("expires_at"),
                _ts("used_at", True),
                sa.Column("used_by", sa.Integer(), nullable=True),
            ],
            [("ix_mka_member_claim_token_member_id", ["member_id"], False, None)],
        ),
        (
            "mka_member_ownership_token",
            lambda: [
                sa.Column("jti", sa.String(), primary_key=True),
                sa.Column("member_id", sa.Integer(), sa.ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False),
                sa.Column("user_id", sa.Integer(), nullable=False),
                sa.Column("claim_epoch", sa.Integer(), nullable=False),
                sa.Column("action", sa.String(), nullable=False),
                _ts("issued_at"),
                _ts("expires_at"),
                _ts("used_at", True),
            ],
            [("ix_mka_member_ownership_token_member_issued", ["member_id", "issued_at"], False, None)],
        ),
        (
            "mka_member_import",
            lambda: [
                _pk(),
                _org_fk(),
                sa.Column("actor_user_id", sa.Integer(), nullable=True),
                sa.Column("file_sha256", sa.String(), nullable=False),
                sa.Column("dry_run", sa.Boolean(), nullable=False),
                sa.Column("partial", sa.Boolean(), nullable=False, server_default=sa.false()),
                sa.Column("counts", _JSON, nullable=True),
                sa.Column("errors", _JSON, nullable=True),
                _ts("created_at"),
            ],
            [("ix_mka_member_import_org_created", ["org_id", "created_at"], False, None)],
        ),
        (
            "mka_member_audit",
            lambda: [
                _pk(),
                _org_fk(),
                sa.Column("actor_user_id", sa.Integer(), nullable=True),
                sa.Column("member_id", sa.Integer(), nullable=True),
                sa.Column("user_id", sa.Integer(), nullable=True),
                sa.Column("action", sa.String(), nullable=False),
                sa.Column("reason", sa.String(), nullable=True),
                _ts("created_at"),
            ],
            [
                ("ix_mka_member_audit_org_created", ["org_id", "created_at"], False, None),
                ("ix_mka_member_audit_member_id", ["member_id"], False, None),
            ],
        ),
        (
            "mka_member_course",
            lambda: [
                _pk(),
                _org_fk(),
                sa.Column("course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="CASCADE"), nullable=False),
                sa.Column("department", sa.String(), nullable=True),
            ],
            [("uq_mka_member_course_org_course", ["org_id", "course_id"], True, None)],
        ),
    ]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, columns, indexes in _tables():
        if not inspector.has_table(table):
            op.create_table(table, *columns())
            inspector = sa.inspect(op.get_bind())
        elif table == "mka_member":  # table bootstrapped by create_all before these columns existed
            present = {c["name"] for c in inspector.get_columns(table)}
            for col in (
                sa.Column("link_status", sa.String(), nullable=True), _ts("provisional_until", True),
                sa.Column("owner_notice", sa.String(), nullable=True),
            ):
                if col.name not in present:
                    op.add_column(table, col)
        existing = {ix["name"] for ix in inspector.get_indexes(table)}
        for name, cols, unique, where in indexes:
            if name in existing:
                continue
            kwargs = {}
            if where:
                kwargs = {"postgresql_where": sa.text(where), "sqlite_where": sa.text(where)}
            op.create_index(name, table, cols, unique=unique, **kwargs)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, _columns, indexes in reversed(_tables()):
        if not inspector.has_table(table):
            continue
        existing = {ix["name"] for ix in inspector.get_indexes(table)}
        for name, *_ in reversed(indexes):
            if name in existing:
                op.drop_index(name, table_name=table)
        op.drop_table(table)
