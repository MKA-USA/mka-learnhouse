"""MKA fork: department goals (programs, milestones, targets, daily snapshots).

Fork-only side tables, so upstream models and tables are never modified. A program groups courses for one department
and term; targets are quarterly goals per metric; snapshots hold one row per (program, date, region, majlis) of
aggregate counts only (no member rows, names, AMC ids, emails or user ids).

``created_by``/``updated_by`` are plain integers (no FK) so history survives user deletion. Dates are ISO strings
(``created_at``/``updated_at``) or ``YYYY-MM-DD`` (``snapshot_date``). Names must stay identical to
``migrations/versions/mka_20261218_goals.py``.
"""

from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

METRICS = ("M1", "M2", "M3", "M4", "M5", "M5p")

_JSON = JSON().with_variant(JSONB(), "postgresql")


def new_program_uuid() -> str:
    return f"goalprog_{uuid4()}"


def _pk() -> Column:
    return Column(Integer, primary_key=True, autoincrement=True)


def _program_fk() -> Column:
    return Column(Integer, ForeignKey("mka_goal_program.id", ondelete="CASCADE"), nullable=False)


def _int0(name: str) -> Any:
    return Field(default=0, sa_column=Column(name, Integer, nullable=False, server_default="0"))


class MkaGoalProgram(SQLModel, table=True):
    __tablename__ = "mka_goal_program"
    __table_args__ = (
        Index("uq_mka_goal_program_uuid", "program_uuid", unique=True),
        Index("ix_mka_goal_program_org_dept_term", "org_id", "department", "term"),
    )

    id: Optional[int] = Field(default=None, sa_column=_pk())
    program_uuid: str = Field(default_factory=new_program_uuid, sa_column=Column(String, nullable=False))
    org_id: int = Field(sa_column=Column(Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False))
    department: str = Field(sa_column=Column(String, nullable=False))
    term: str = Field(sa_column=Column(String, nullable=False))  # e.g. "2026-27"
    name: str = Field(sa_column=Column(String, nullable=False))
    objective: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # True when created by ensure_default_programs
    auto: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    created_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    updated_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    created_at: str = Field(sa_column=Column(String, nullable=False))
    updated_at: str = Field(sa_column=Column(String, nullable=False))


class MkaGoalProgramCourse(SQLModel, table=True):
    __tablename__ = "mka_goal_program_course"
    __table_args__ = (UniqueConstraint("program_id", "course_id", name="uq_mka_goal_program_course"),)

    id: Optional[int] = Field(default=None, sa_column=_pk())
    program_id: int = Field(sa_column=_program_fk())
    course_id: int = Field(sa_column=Column(Integer, ForeignKey("course.id", ondelete="CASCADE"), nullable=False))
    position: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))


class MkaGoalMilestone(SQLModel, table=True):
    __tablename__ = "mka_goal_milestone"
    __table_args__ = (Index("ix_mka_goal_milestone_program", "program_id"),)

    id: Optional[int] = Field(default=None, sa_column=_pk())
    program_id: int = Field(sa_column=_program_fk())
    name: str = Field(sa_column=Column(String, nullable=False))
    anchor_activity_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, ForeignKey("activity.id", ondelete="SET NULL"), nullable=True)
    )
    created_at: str = Field(sa_column=Column(String, nullable=False))


class MkaGoalTarget(SQLModel, table=True):
    __tablename__ = "mka_goal_target"
    __table_args__ = (
        # NULL milestone/assignment must still collide (metrics without a subject), so the NULLs are coalesced to 0.
        Index(
            "uq_mka_goal_target_key",
            "program_id",
            "quarter",
            "metric",
            func.coalesce(Column("milestone_id"), 0),
            func.coalesce(Column("assignment_id"), 0),
            unique=True,
        ),
    )

    id: Optional[int] = Field(default=None, sa_column=_pk())
    program_id: int = Field(sa_column=_program_fk())
    quarter: int = Field(sa_column=Column(Integer, nullable=False))  # 1-4
    metric: str = Field(sa_column=Column(String, nullable=False))  # METRICS
    milestone_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, ForeignKey("mka_goal_milestone.id", ondelete="CASCADE"), nullable=True)
    )
    assignment_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, ForeignKey("assignment.id", ondelete="CASCADE"), nullable=True)
    )
    target_value: float = Field(sa_column=Column(Float, nullable=False))
    updated_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    updated_at: str = Field(sa_column=Column(String, nullable=False))


class MkaGoalSnapshot(SQLModel, table=True):
    __tablename__ = "mka_goal_snapshot"
    __table_args__ = (
        UniqueConstraint("program_id", "snapshot_date", "region", "majlis", name="uq_mka_goal_snapshot_key"),
        Index("ix_mka_goal_snapshot_org_date", "org_id", "snapshot_date"),
    )

    id: Optional[int] = Field(default=None, sa_column=_pk())
    org_id: int = Field(sa_column=Column(Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False))
    program_id: int = Field(sa_column=_program_fk())
    snapshot_date: str = Field(sa_column=Column(String, nullable=False))  # YYYY-MM-DD
    region: str = Field(sa_column=Column(String, nullable=False))
    majlis: str = Field(sa_column=Column(String, nullable=False))
    roster: int = _int0("roster")
    claimed: int = _int0("claimed")
    unconfirmed: int = _int0("unconfirmed")
    not_started: int = _int0("not_started")
    in_progress: int = _int0("in_progress")
    completed: int = _int0("completed")
    lessons_done_sum: int = _int0("lessons_done_sum")
    progress_sum: float = Field(default=0.0, sa_column=Column("progress_sum", Float, nullable=False, server_default="0"))
    lesson_count: int = _int0("lesson_count")
    milestones: dict = Field(default_factory=dict, sa_column=Column("milestones", _JSON, nullable=False))  # {milestone_id: reached}
    scored_count: int = _int0("scored_count")
    score_sum: float = Field(default=0.0, sa_column=Column("score_sum", Float, nullable=False, server_default="0"))
    passed: dict = Field(default_factory=dict, sa_column=Column("passed", _JSON, nullable=False))  # {assignment_id: n}
    # False for a backfilled day: scores are current-only, so a backfill stores none and reads as "not recorded"
    scores_recorded: bool = Field(default=True, sa_column=Column("scores_recorded", Boolean, nullable=False, server_default=true()))
    created_at: str = Field(sa_column=Column(String, nullable=False))
