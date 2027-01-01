"""MKA fork: read, save and delete users' AI keys. Every change is audited with provider + last4 only.

Every clear path goes through ``_mark_cleared`` first: it locks the user row and bumps the account's counter, so a
save whose provider check was still running can't put a key back afterwards."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from sqlalchemy import func, update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_byok import MkaUserAiKey, MkaUserAiKeyAudit, MkaUserAiKeyEpoch
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.services.mka.byok import crypto

SAVED = "byok_key_saved"
REMOVED = "byok_key_removed"
CLEARED_HOLDER_CHANGE = "byok_key_cleared_holder_change"
ERASED = "byok_key_erased"


async def get_key(db: AsyncSession, user_id: int) -> Optional[MkaUserAiKey]:
    return (await db.execute(select(MkaUserAiKey).where(MkaUserAiKey.user_id == user_id))).scalars().first()


async def get_epoch(db: AsyncSession, user_id: int) -> int:
    # the column, not the entity: never a copy already in the session
    stmt = select(MkaUserAiKeyEpoch.epoch).where(MkaUserAiKeyEpoch.user_id == user_id)
    return (await db.execute(stmt)).scalars().first() or 0


async def _mark_cleared(db: AsyncSession, user_id: int) -> None:
    from src.services.mka.attributes import lock_user_row  # lazy: avoids an import cycle

    await lock_user_row(db, user_id)
    row = await db.get(MkaUserAiKeyEpoch, user_id, populate_existing=True)
    if row is None:
        row = MkaUserAiKeyEpoch(user_id=user_id, epoch=0)
    row.epoch += 1
    db.add(row)
    await db.flush()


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
    await _mark_cleared(db, user_id)
    row = await get_key(db, user_id)
    if row is None:
        await db.commit()
        return False
    _audit(db, row, user_id, REMOVED)
    await db.delete(row)
    await db.commit()
    return True


async def clear_key_for_user(db: AsyncSession, user_id: int, actor_user_id: Optional[int]) -> bool:
    """Delete this account's key (office handed over). No commit: the caller's transaction carries it."""
    await _mark_cleared(db, user_id)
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


async def clear_keys_for_emails(
    db: AsyncSession, org_id: int, emails: Iterable[str], actor_user_id: Optional[int]
) -> int:
    """Delete the keys of this org's accounts with these emails (office holder changed). No commit: the caller's
    transaction carries it."""
    wanted = sorted({e.strip().lower() for e in emails if e})
    if not wanted:
        return 0
    stmt = (
        select(User.id)
        .join(UserOrganization, UserOrganization.user_id == User.id)  # type: ignore[arg-type]
        .where(UserOrganization.org_id == org_id, func.lower(User.email).in_(wanted))
    )
    user_ids = sorted(set((await db.execute(stmt)).scalars().all()))  # one lock order for every caller
    cleared = 0
    for user_id in user_ids:
        await _mark_cleared(db, user_id)
        row = await get_key(db, user_id)
        if row is not None:
            _audit(db, row, actor_user_id, CLEARED_HOLDER_CHANGE)
            await db.delete(row)
            cleared += 1
    return cleared


async def erase_user(db: AsyncSession, user_id: int) -> None:
    """GDPR anonymise: delete the key and blank the key digits in this account's audit rows. No commit."""
    await _mark_cleared(db, user_id)
    row = await get_key(db, user_id)
    if row is not None:
        _audit(db, row, None, ERASED)
        await db.delete(row)
        await db.flush()
    await db.execute(update(MkaUserAiKeyAudit).where(MkaUserAiKeyAudit.user_id == user_id).values(key_last4=""))
