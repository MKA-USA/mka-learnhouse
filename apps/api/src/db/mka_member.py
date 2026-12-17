"""MKA fork: member roster (Salesforce Khuddam) and claimable membership.

Roster rows exist for every Khadim, whether or not they have an account. A row
is linked to a LearnHouse user (``user_id``) only when claimed. Fork-only side
tables, so upstream models and tables are never modified.

``actor``/``decided_by``/``issued_by``/``used_by`` columns are plain integers
(no FK) so that history survives user deletion. ``mka_member.user_id`` is the
one FK to ``user`` that matters: it is SET NULL so deleting an account frees the
roster row.
"""

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

# signup_amc is a PROVISIONAL link (link_status="provisional"); every other method links confirmed.
CLAIM_METHODS = ("import_match", "signup_amc", "claim_link", "qaid_approved", "admin")
CLAIM_STATUSES = ("pending", "approved", "rejected", "superseded", "expired")
CLAIM_SOURCES = ("signup_amc", "profile_gate", "import_match")
LINK_STATUSES = ("provisional", "confirmed")
OWNERSHIP_ACTIONS = ("confirm", "reject")
PROVISIONAL_DAYS = 30

_JSON = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _org_fk() -> Column:
    return Column(Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=False)


class MkaMember(SQLModel, table=True):
    __tablename__ = "mka_member"
    __table_args__ = (
        Index("uq_mka_member_org_sf_contact", "org_id", "sf_contact_id", unique=True),
        # amc_id is nullable (cleared mid-import); NULLs never collide.
        Index("uq_mka_member_org_amc", "org_id", "amc_id", unique=True),
        # One roster row per account. Partial on Postgres; SQLite/NULLs are already distinct.
        Index(
            "uq_mka_member_org_user",
            "org_id",
            "user_id",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
            sqlite_where=text("user_id IS NOT NULL"),
        ),
        Index("ix_mka_member_org_region", "org_id", "region"),
        Index("ix_mka_member_org_majlis", "org_id", "majlis"),
        Index("ix_mka_member_sf_email", "sf_email"),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    sf_contact_id: str = Field(sa_column=Column(String, nullable=False))
    amc_id: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    first_name: str = Field(default="", sa_column=Column(String, nullable=False, server_default=""))
    last_name: str = Field(default="", sa_column=Column(String, nullable=False, server_default=""))
    sf_email: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    majlis: str = Field(sa_column=Column(String, nullable=False))
    region: str = Field(sa_column=Column(String, nullable=False))
    halqa: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    tanzeem: str = Field(sa_column=Column(String, nullable=False))
    sf_status: str = Field(sa_column=Column(String, nullable=False))
    sf_last_modified: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    # sf_status active AND tanzeem == khadim AND seen in the latest full import
    active: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    user_id: Optional[int] = Field(
        default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    )
    # bumped on every unlink/relink; invalidates outstanding claim links
    claim_epoch: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    claimed_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    claim_method: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    # 'provisional' (self-claim, last name matched; counts as linked, auto-confirms at provisional_until) | 'confirmed'
    # | NULL (unlinked). Written only by link_member / the Qaid decision / confirm_stale_provisional / unlink.
    link_status: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    provisional_until: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    # Roster-email owner notice for a provisional link made with a DIFFERENT roster email: NULL | 'required' (set with
    # the link) | 'sent' (set after delivery). Auto-confirm never runs while it is 'required'. Cleared on unlink/confirm.
    owner_notice: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    last_import_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaMemberClaim(SQLModel, table=True):
    __tablename__ = "mka_member_claim"
    __table_args__ = (
        Index("uq_mka_member_claim_member_user", "member_id", "user_id", unique=True),
        Index("ix_mka_member_claim_org_status", "org_id", "status"),
        Index("ix_mka_member_claim_user_id", "user_id"),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    member_id: int = Field(sa_column=Column(Integer, ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False))
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False))
    source: str = Field(sa_column=Column(String, nullable=False))  # CLAIM_SOURCES
    status: str = Field(default="pending", sa_column=Column(String, nullable=False))  # CLAIM_STATUSES
    reason: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    decided_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    decided_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))


class MkaMemberClaimToken(SQLModel, table=True):
    __tablename__ = "mka_member_claim_token"
    __table_args__ = (Index("ix_mka_member_claim_token_member_id", "member_id"),)

    jti: str = Field(sa_column=Column(String, primary_key=True))
    member_id: int = Field(sa_column=Column(Integer, ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False))
    claim_epoch: int = Field(sa_column=Column(Integer, nullable=False))  # epoch at issue
    issued_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    issued_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime, nullable=False))
    used_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    used_by: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))


class MkaMemberOwnershipToken(SQLModel, table=True):
    """Single-use token mailed to a roster email so its owner can confirm or reject a provisional link (bound to
    member, account and ``claim_epoch``; ``action`` is ``confirm`` or ``reject``). ``user_id`` is a plain integer
    (no FK) like the other history columns."""

    __tablename__ = "mka_member_ownership_token"
    __table_args__ = (Index("ix_mka_member_ownership_token_member_issued", "member_id", "issued_at"),)

    jti: str = Field(sa_column=Column(String, primary_key=True))
    member_id: int = Field(sa_column=Column(Integer, ForeignKey("mka_member.id", ondelete="CASCADE"), nullable=False))
    user_id: int = Field(sa_column=Column(Integer, nullable=False))
    claim_epoch: int = Field(sa_column=Column(Integer, nullable=False))
    action: str = Field(sa_column=Column(String, nullable=False))  # OWNERSHIP_ACTIONS
    issued_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime, nullable=False))
    used_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))


class MkaMemberImport(SQLModel, table=True):
    __tablename__ = "mka_member_import"
    __table_args__ = (Index("ix_mka_member_import_org_created", "org_id", "created_at"),)

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    actor_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    file_sha256: str = Field(sa_column=Column(String, nullable=False))
    dry_run: bool = Field(default=True, sa_column=Column(Boolean, nullable=False))
    partial: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    counts: Optional[Any] = Field(default=None, sa_column=Column(_JSON, nullable=True))
    errors: Optional[Any] = Field(default=None, sa_column=Column(_JSON, nullable=True))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaMemberAudit(SQLModel, table=True):
    __tablename__ = "mka_member_audit"
    __table_args__ = (
        Index("ix_mka_member_audit_org_created", "org_id", "created_at"),
        Index("ix_mka_member_audit_member_id", "member_id"),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    # plain ints (no FK): the trail must survive member/user deletion
    actor_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    member_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    action: str = Field(sa_column=Column(String, nullable=False))
    reason: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaMemberViewAudit(SQLModel, table=True):
    """One row per request that returned (or was refused) roster identity data. No PII by construction: ids, the
    endpoint, the scope/filters, the identity tier served and the row count. Written by ``member_view_audit``."""

    __tablename__ = "mka_member_view_audit"
    __table_args__ = (Index("ix_mka_member_view_audit_org_created", "org_id", "created_at"),)

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    actor_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))  # None: API token
    action: str = Field(sa_column=Column(String, nullable=False))  # view_queue | view_report
    scope: str = Field(sa_column=Column(String, nullable=False))  # all | majlis=<name> | region=<name> | ...
    filters: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))  # state=..., course=<uuid>
    tier: str = Field(sa_column=Column(String, nullable=False))  # token | national | region | majlis | admin
    row_count: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    created_at: datetime = Field(default_factory=utcnow, sa_column=Column(DateTime, nullable=False))


class MkaMemberCourse(SQLModel, table=True):
    """Member-wide course setting: which course counts for the whole roster, per department."""

    __tablename__ = "mka_member_course"
    __table_args__ = (Index("uq_mka_member_course_org_course", "org_id", "course_id", unique=True),)

    id: Optional[int] = Field(default=None, sa_column=Column(Integer, primary_key=True, autoincrement=True))
    org_id: int = Field(sa_column=_org_fk())
    course_id: int = Field(sa_column=Column(Integer, ForeignKey("course.id", ondelete="CASCADE"), nullable=False))
    department: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
