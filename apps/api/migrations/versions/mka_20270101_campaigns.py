"""MKA fork: course campaign tables

Revision ID: mka_20270101_campaigns
Revises: mka_20261219_byok
Create Date: 2027-01-01

Idempotent (the API may have bootstrapped the tables with ``SQLModel.metadata.create_all``). Names must stay identical
to ``src/db/mka_campaigns.py``.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "mka_20270101_campaigns"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: Union[str, None] = "mka_20261219_byok"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json():
    return sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("mka_course_due"):
        op.create_table(
            "mka_course_due",
            sa.Column(
                "course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="CASCADE"),
                primary_key=True, autoincrement=False,
            ),
            sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
            sa.Column("due_on", sa.Date(), nullable=False),
            sa.Column("updated_by", sa.Integer(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_mka_course_due_org_id", "mka_course_due", ["org_id"])
    if not insp.has_table("mka_campaign"):
        op.create_table(
            "mka_campaign",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("campaign_uuid", sa.String(), nullable=False),
            sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("subject", sa.String(), nullable=False),
            sa.Column("intro", sa.Text(), nullable=False),
            sa.Column("course_ids", _json(), nullable=False),
            sa.Column("people", _json(), nullable=False),
            sa.Column("schedule", sa.String(), nullable=False),
            sa.Column("escalation_emails", _json(), nullable=False),
            sa.Column("escalation_dates", _json(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("department", sa.String(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("approved_by", sa.Integer(), nullable=True),
            sa.Column("approved_audience", sa.Integer(), nullable=True),
            sa.Column("launched_on", sa.Date(), nullable=True),
            sa.Column("review_note", sa.Text(), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "status IN ('draft','pending_approval','active','paused','finished','cancelled')",
                name="ck_mka_campaign_status",
            ),
            sa.CheckConstraint("schedule IN ('ramp','weekly','once')", name="ck_mka_campaign_schedule"),
        )
        op.create_index("uq_mka_campaign_uuid", "mka_campaign", ["campaign_uuid"], unique=True)
        op.create_index("ix_mka_campaign_org_id", "mka_campaign", ["org_id"])
    if not insp.has_table("mka_campaign_coverage"):
        op.create_table(
            "mka_campaign_coverage",
            sa.Column(
                "campaign_id", sa.Integer(), sa.ForeignKey("mka_campaign.id", ondelete="CASCADE"),
                primary_key=True, autoincrement=False,
            ),
            sa.Column(
                "user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"),
                primary_key=True, autoincrement=False,
            ),
            sa.Column("test_mode", sa.Boolean(), primary_key=True, autoincrement=False),
            sa.Column("covered_on", sa.Date(), nullable=False),
        )
        op.create_index("ix_mka_campaign_coverage_user_id", "mka_campaign_coverage", ["user_id"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in ("mka_campaign_coverage", "mka_campaign", "mka_course_due"):
        if insp.has_table(table):
            op.drop_table(table)
