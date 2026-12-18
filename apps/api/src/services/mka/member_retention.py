"""MKA fork: retention for the member roster's audit trail (leadership decision: keep it 3 years, issue #74).

:func:`purge_expired` deletes rows older than the cutoff from ``mka_member_audit``, ``mka_member_import`` and
``mka_member_view_audit``, in batches, and returns COUNTS only (nothing about the rows is logged). It never touches
``mka_member`` (the roster itself), claim tokens, or claims; audit rows of a member with a still-pending claim are kept.
The window is ``AUDIT_RETENTION_DAYS`` (1095), overridable with ``MKA_MEMBER_AUDIT_RETENTION_DAYS`` and never below
``MIN_RETENTION_DAYS`` (365): a typo cannot wipe the trail. Called by the daily cron endpoint
(``routers/mka_member_retention.py``). All timestamps are naive UTC ``DateTime`` columns.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberImport, MkaMemberViewAudit, utcnow

logger = logging.getLogger(__name__)

AUDIT_RETENTION_DAYS = 1095
MIN_RETENTION_DAYS = 365
BATCH_SIZE = 5000
ENV_VAR = "MKA_MEMBER_AUDIT_RETENTION_DAYS"


def retention_days() -> int:
    """The effective window in days: the env override (an integer, clamped to >= 365) or the 1095-day default."""
    raw = (os.getenv(ENV_VAR) or "").strip()
    if not raw:
        return AUDIT_RETENTION_DAYS
    try:
        days = int(raw)
    except ValueError:
        logger.warning("%s is not an integer; using the default %s days", ENV_VAR, AUDIT_RETENTION_DAYS)
        return AUDIT_RETENTION_DAYS
    return max(days, MIN_RETENTION_DAYS)


def _cutoff(now: Optional[datetime]) -> datetime:
    moment = now or utcnow()
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment - timedelta(days=retention_days())


async def _purge_table(db: AsyncSession, model, cutoff: datetime, *, dry_run: bool, batch_size: int, keep=None) -> int:
    conditions = [model.created_at < cutoff]
    if keep is not None:
        conditions.append(keep)
    if dry_run:
        return int((await db.execute(select(func.count()).select_from(model).where(*conditions))).scalar() or 0)
    total = 0
    while True:
        ids = (await db.execute(select(model.id).where(*conditions).limit(batch_size))).scalars().all()
        if not ids:
            break
        await db.execute(delete(model).where(model.id.in_(ids)))  # type: ignore[attr-defined]
        await db.commit()
        total += len(ids)
        if len(ids) < batch_size:
            break
    return total


async def count_office_linked(db: AsyncSession) -> int:
    """Roster members currently linked to an OFFICE account (a count only; never unlinks, never names anyone).
    Membership belongs on the personal account, so a non-zero count is a list of links a Qaid must move by hand."""
    from src.services.mka.member_office import office_user_ids  # lazy

    linked = [u for u in (await db.execute(select(MkaMember.user_id).where(MkaMember.user_id.is_not(None)))).scalars().all()]  # type: ignore[union-attr]
    office = await office_user_ids(db, linked)
    return sum(1 for u in linked if u in office)


async def purge_expired(
    db: AsyncSession, *, dry_run: bool = False, now: Optional[datetime] = None, batch_size: int = BATCH_SIZE
) -> dict:
    """Delete (or, ``dry_run``, count) expired audit / import / view-audit rows. Commits per batch. Counts only."""
    cutoff = _cutoff(now)
    pending_members = select(MkaMemberClaim.member_id).where(MkaMemberClaim.status == "pending")
    keep_audit = (MkaMemberAudit.member_id.is_(None)) | (MkaMemberAudit.member_id.notin_(pending_members))  # type: ignore[union-attr,attr-defined]
    counts = {
        "audit": await _purge_table(db, MkaMemberAudit, cutoff, dry_run=dry_run, batch_size=batch_size, keep=keep_audit),
        "imports": await _purge_table(db, MkaMemberImport, cutoff, dry_run=dry_run, batch_size=batch_size),
        "view_audit": await _purge_table(db, MkaMemberViewAudit, cutoff, dry_run=dry_run, batch_size=batch_size),
    }
    office_linked = await count_office_linked(db)  # report only: never auto-unlinked
    if office_linked:
        logger.warning("MKA roster: %s member(s) are linked to an office account; move them to the personal account", office_linked)
    logger.info(
        "MKA member audit retention dry_run=%s days=%s audit=%s imports=%s view_audit=%s",
        dry_run, retention_days(), counts["audit"], counts["imports"], counts["view_audit"],
    )
    return {"dry_run": dry_run, "retention_days": retention_days(), **counts, "office_linked_members": office_linked}


__all__ = ["AUDIT_RETENTION_DAYS", "MIN_RETENTION_DAYS", "retention_days", "purge_expired", "count_office_linked"]
