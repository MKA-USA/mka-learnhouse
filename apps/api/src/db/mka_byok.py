"""MKA fork: bring-your-own AI key.

Fork-only side tables. One key per user (``mka_user_ai_key``), encrypted with Fernet, and a per-user counter of clears (``mka_user_ai_key_epoch``); the audit table holds the
provider and the key's last 4 characters only, never the key. Names must stay identical to
``migrations/versions/mka_20261219_byok.py``.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlmodel import Field, SQLModel

PROVIDERS = ("fireworks", "openai", "anthropic", "openrouter")


def _pk() -> Column:
    return Column(Integer, primary_key=True, autoincrement=True)


class MkaUserAiKey(SQLModel, table=True):
    __tablename__ = "mka_user_ai_key"
    __table_args__ = (Index("uq_mka_user_ai_key_user", "user_id", unique=True),)

    id: Optional[int] = Field(default=None, sa_column=_pk())
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False))
    provider: str = Field(sa_column=Column(String(20), nullable=False))  # one of PROVIDERS (checked in code)
    model: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True))
    key_ciphertext: str = Field(sa_column=Column(Text, nullable=False))
    key_last4: str = Field(sa_column=Column(String(4), nullable=False))
    created_at: datetime = Field(default_factory=datetime.utcnow, sa_column=Column(DateTime, nullable=False))
    updated_at: datetime = Field(default_factory=datetime.utcnow, sa_column=Column(DateTime, nullable=False))
    last_verified_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    last_error: Optional[str] = Field(default=None, sa_column=Column(String(40), nullable=True))  # short code only


class MkaUserAiKeyEpoch(SQLModel, table=True):
    """Bumped by every path that clears a key (or would, had there been one): a save that started earlier is refused."""

    __tablename__ = "mka_user_ai_key_epoch"

    user_id: int = Field(
        sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    )
    epoch: int = Field(default=0, sa_column=Column(Integer, nullable=False))


class MkaUserAiKeyAudit(SQLModel, table=True):
    __tablename__ = "mka_user_ai_key_audit"
    __table_args__ = (Index("ix_mka_user_ai_key_audit_user", "user_id"),)

    id: Optional[int] = Field(default=None, sa_column=_pk())
    # plain ints (no FK): the trail survives user deletion
    user_id: int = Field(sa_column=Column(Integer, nullable=False))
    actor_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))  # None: API token
    action: str = Field(sa_column=Column(String, nullable=False))
    provider: str = Field(sa_column=Column(String(20), nullable=False))
    key_last4: str = Field(sa_column=Column(String(4), nullable=False))
    created_at: datetime = Field(default_factory=datetime.utcnow, sa_column=Column(DateTime, nullable=False))
