"""MKA fork: read, save and delete users' AI keys. Every change is audited with provider + last4 only."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_byok import MkaUserAiKey, MkaUserAiKeyAudit
from src.db.users import User
from src.services.mka.byok import crypto

SAVED = "byok_key_saved"
REMOVED = "byok_key_removed"
CLEARED_HOLDER_CHANGE = "byok_key_cleared_holder_change"


async def get_key(db: AsyncSession, user_id: int) -> Optional[MkaUserAiKey]:
    return (await db.execute(select(MkaUserAiKey).where(MkaUserAiKey.user_id == user_id))).scalars().first()


def _audit(db: AsyncSession, row: MkaUserAiKey, actor_user_id: Optional[int], action: str) -> None:
    db.add(
        MkaUserAiKeyAudit(
            user_id=row.user_id, actor_user_id=actor_user_id, action=action,
            provider=row.provider, key_last4=row.key_last4,
        )
    )


async def save_key(
    db: AsyncSession, user_id: int, *, provider: str, api_key: str, model: Optional[str]
) -> MkaUserAiKey:
    """Store an already verified key (commits)."""
    now = datetime.utcnow()
    row = await get_key(db, user_id)
    if row is None:
        row = MkaUserAiKey(user_id=user_id, provider=provider, key_ciphertext="", key_last4="", created_at=now)
    row.provider, row.model = provider, model
    row.key_ciphertext, row.key_last4 = crypto.encrypt(api_key), api_key[-4:]
    row.updated_at = row.last_verified_at = now
    row.last_error = None
    db.add(row)
    _audit(db, row, user_id, SAVED)
    await db.commit()
    return row


async def delete_key(db: AsyncSession, user_id: int) -> bool:
    row = await get_key(db, user_id)
    if row is None:
        return False
    _audit(db, row, user_id, REMOVED)
    await db.delete(row)
    await db.commit()
    return True


async def clear_key_for_user(db: AsyncSession, user_id: int, actor_user_id: Optional[int]) -> bool:
    """Delete this account's key (office handed over). No commit: the caller's transaction carries it."""
    row = await get_key(db, user_id)
    if row is None:
        return False
    _audit(db, row, actor_user_id, CLEARED_HOLDER_CHANGE)
    await db.delete(row)
    return True


async def set_error(db: AsyncSession, user_id: int, ciphertext: str, code: str) -> None:
    """Record a short error code, only if the stored key is still the one that failed (commits)."""
    row = await get_key(db, user_id)
    if row is not None and row.key_ciphertext == ciphertext:
        row.last_error = code
        row.updated_at = datetime.utcnow()
        db.add(row)
        await db.commit()


async def clear_keys_for_emails(db: AsyncSession, emails: Iterable[str], actor_user_id: Optional[int]) -> int:
    """Delete the keys of the accounts with these emails (office holder changed). No commit: the caller's
    transaction carries it."""
    wanted = sorted({e.strip().lower() for e in emails if e})
    if not wanted:
        return 0
    rows = (
        await db.execute(
            select(MkaUserAiKey)
            .join(User, User.id == MkaUserAiKey.user_id)  # type: ignore[arg-type]
            .where(func.lower(User.email).in_(wanted))
        )
    ).scalars().all()
    for row in rows:
        _audit(db, row, actor_user_id, CLEARED_HOLDER_CHANGE)
        await db.delete(row)
    return len(rows)
