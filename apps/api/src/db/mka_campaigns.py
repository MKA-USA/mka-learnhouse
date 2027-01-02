"""MKA fork: course campaigns (email officeholders about required courses they still owe).

* ``mka_course_due``        one due date per course.
* ``mka_campaign``          a campaign; ``created_by`` / ``updated_by`` / ``approved_by`` are plain ids (no FK to
                            ``user``: nothing here may block account deletion).
* ``mka_campaign_coverage`` the day a person was covered by a campaign, kept apart for test and real runs.

Timestamps are naive UTC. Names/constraints MUST match ``migrations/versions/mka_20270101_campaigns.py``.
"""

from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.db.mka_automation import utcnow

CAMPAIGN_STATUSES = ("draft", "pending_approval", "active", "paused", "finished", "cancelled")
SCHEDULES = ("ramp", "weekly", "once")

_JSON = JSON().with_variant(JSONB(), "postgresql")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _course_pk() -> Column:
    return Column(Integer, ForeignKey("course.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)


def _org_fk() -> Column:
    return Column(Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False)


class MkaCourseDue(SQLModel, table=True):
    __tablename__ = "mka_course_due"
    __table_args__ = (Index("ix_mka_course_due_org_id", "org_id"),)

    course_id: int = Field(sa_column=_course_pk())
    org_id: int = Field(sa_column=_org_fk())
    due_on: date = Field(sa_column=Column(Date, nullable=False))
    updated_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    updated_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaCampaign(SQLModel, table=True):
    __tablename__ = "mka_campaign"
    __table_args__ = (
        CheckConstraint(_in("status", CAMPAIGN_STATUSES), name="ck_mka_campaign_status"),
        CheckConstraint(_in("schedule", SCHEDULES), name="ck_mka_campaign_schedule"),
        Index("uq_mka_campaign_uuid", "campaign_uuid", unique=True),
        Index("ix_mka_campaign_org_id", "org_id"),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    campaign_uuid: str = Field(sa_column=Column(String, nullable=False))
    org_id: int = Field(sa_column=_org_fk())
    name: str = Field(sa_column=Column(String, nullable=False))
    subject: str = Field(sa_column=Column(String, nullable=False))
    intro: str = Field(default="", sa_column=Column(Text, nullable=False))
    course_ids: list[int] = Field(default_factory=list, sa_column=Column(_JSON, nullable=False))
    people: dict = Field(default_factory=dict, sa_column=Column(_JSON, nullable=False))  # departments, levels, roles
    schedule: str = Field(sa_column=Column(String, nullable=False))  # one of SCHEDULES
    escalation_emails: list[str] = Field(default_factory=list, sa_column=Column(_JSON, nullable=False))
    escalation_dates: list[str] = Field(default_factory=list, sa_column=Column(_JSON, nullable=False))  # ISO dates
    status: str = Field(default="draft", sa_column=Column(String, nullable=False))  # one of CAMPAIGN_STATUSES
    department: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    created_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    approved_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    approved_audience: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    launched_on: Optional[date] = Field(default=None, sa_column=Column(Date, nullable=True))
    review_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    version: int = Field(default=1, sa_column=Column(Integer, nullable=False))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaCampaignCoverage(SQLModel, table=True):
    __tablename__ = "mka_campaign_coverage"
    __table_args__ = (Index("ix_mka_campaign_coverage_user_id", "user_id"),)

    campaign_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("mka_campaign.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
        )
    )
    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    )
    test_mode: bool = Field(default=False, sa_column=Column(Boolean, primary_key=True, autoincrement=False))
    covered_on: date = Field(sa_column=Column(Date, nullable=False))
