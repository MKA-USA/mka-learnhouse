"""MKA fork: department goals tables

Revision ID: mka_20261218_goals
Revises: mka_20261217_mask_audit_amc
Create Date: 2026-12-18

Idempotent (the API may have bootstrapped the tables with ``SQLModel.metadata.create_all``). Names must stay identical
to ``src/db/mka_goals.py``. The target uniqueness is an expression index so NULL milestone/assignment still collide.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "mka_20261218_goals"  # <= 32 chars: alembic_version.version_num is varchar(32)
down_revision: Union[str, None] = "mka_20261217_mask_audit_amc"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
# Drop order is the reverse of creation (children first).
TABLES = (
    "mka_goal_program",
    "mka_goal_program_course",
    "mka_goal_milestone",
    "mka_goal_target",
    "mka_goal_snapshot",
)


def _pk() -> sa.Column:
    return sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True)


def _program_fk() -> sa.Column:
    return sa.Column("program_id", sa.Integer(), sa.ForeignKey("mka_goal_program.id", ondelete="CASCADE"), nullable=False)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False, server_default="0")


def _create(inspector: sa.Inspector, table: str, *items: sa.SchemaItem) -> bool:
    if inspector.has_table(table):
        return False
    op.create_table(table, *items)
    return True


def _index(table: str, name: str, columns: list, unique: bool = False) -> None:
    existing = {ix["name"] for ix in sa.inspect(op.get_bind()).get_indexes(table)}
    if name not in existing:
        op.create_index(name, table, columns, unique=unique)


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())

    _create(
        insp,
        "mka_goal_program",
        _pk(),
        sa.Column("program_uuid", sa.String(), nullable=False),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("department", sa.String(), nullable=False),
        sa.Column("term", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("objective", sa.Text(), nullable=True),
        sa.Column("auto", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
    )
    _index("mka_goal_program", "uq_mka_goal_program_uuid", ["program_uuid"], unique=True)
    _index("mka_goal_program", "ix_mka_goal_program_org_dept_term", ["org_id", "department", "term"])

    _create(
        insp,
        "mka_goal_program_course",
        _pk(),
        _program_fk(),
        sa.Column("course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("program_id", "course_id", name="uq_mka_goal_program_course"),
    )

    _create(
        insp,
        "mka_goal_milestone",
        _pk(),
        _program_fk(),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("anchor_activity_id", sa.Integer(), sa.ForeignKey("activity.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
    )
    _index("mka_goal_milestone", "ix_mka_goal_milestone_program", ["program_id"])

    _create(
        insp,
        "mka_goal_target",
        _pk(),
        _program_fk(),
        sa.Column("quarter", sa.Integer(), nullable=False),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("milestone_id", sa.Integer(), sa.ForeignKey("mka_goal_milestone.id", ondelete="CASCADE"), nullable=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("assignment.id", ondelete="CASCADE"), nullable=True),
        sa.Column("target_value", sa.Float(), nullable=False),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.String(), nullable=False),
    )
    # Expression indexes are not reflected by SQLAlchemy, so idempotency comes from IF NOT EXISTS (Postgres + SQLite).
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_mka_goal_target_key ON mka_goal_target "
        "(program_id, quarter, metric, coalesce(milestone_id, 0), coalesce(assignment_id, 0))"
    )

    _create(
        insp,
        "mka_goal_snapshot",
        _pk(),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        _program_fk(),
        sa.Column("snapshot_date", sa.String(), nullable=False),
        sa.Column("region", sa.String(), nullable=False),
        sa.Column("majlis", sa.String(), nullable=False),
        _count("roster"),
        _count("claimed"),
        _count("unconfirmed"),
        _count("not_started"),
        _count("in_progress"),
        _count("completed"),
        _count("lessons_done_sum"),
        sa.Column("progress_sum", sa.Float(), nullable=False, server_default="0"),
        _count("lesson_count"),
        sa.Column("milestones", _JSON, nullable=False),
        _count("scored_count"),
        sa.Column("score_sum", sa.Float(), nullable=False, server_default="0"),
        sa.Column("passed", _JSON, nullable=False),
        sa.Column("scores_recorded", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.UniqueConstraint("program_id", "snapshot_date", "region", "majlis", name="uq_mka_goal_snapshot_key"),
    )
    _index("mka_goal_snapshot", "ix_mka_goal_snapshot_org_date", ["org_id", "snapshot_date"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table in reversed(TABLES):
        if insp.has_table(table):
            op.drop_table(table)
