"""MKA fork: the Qaid approval queue and the unclaimed list (member roster, Task 6).

Every read and decision here goes through ``member_claim_token.scope_manages_member`` (superadmin, org ADMIN, or a
majlis/region Qaid whose unit matches the member; never maintainers, department Mohtamims or API tokens). A row
outside the caller's scope is never returned.

Pending claims older than ``PENDING_TTL`` (60 days) are ``expired``: :func:`expire_stale` flips them (committing)
whenever the queue is read or a decision is attempted, and every query here also excludes them by age.
"""

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaim, utcnow
from src.db.users import User
from src.services.mka.compliance_scope import Scope, resolve_scope
from src.services.mka.member_claim_token import scope_manages_member
from src.services.mka.member_link import audit

logger = logging.getLogger(__name__)

PENDING_TTL = timedelta(days=60)
STATES = ("unclaimed", "pending", "linked", "all")


def cutoff(now: Optional[datetime] = None) -> datetime:
    return (now or utcnow()) - PENDING_TTL


def is_expired(claim: MkaMemberClaim, now: Optional[datetime] = None) -> bool:
    return claim.created_at < cutoff(now)


async def expire_stale(db: AsyncSession, org_id: int) -> int:
    """Flip this org's pending claims older than 60 days to ``expired`` and commit, auditing ONLY the rows this call
    flipped (``claim_expired``, via ``UPDATE ... RETURNING``, so concurrent readers never double-audit). Returns the
    number flipped."""
    flipped = (
        await db.execute(
            update(MkaMemberClaim)
            .where(
                MkaMemberClaim.org_id == org_id,
                MkaMemberClaim.status == "pending",
                MkaMemberClaim.created_at < cutoff(),  # type: ignore[arg-type]
            )
            .values(status="expired", decided_at=utcnow())
            .returning(MkaMemberClaim.id, MkaMemberClaim.member_id, MkaMemberClaim.user_id)
        )
    ).all()
    for _id, member_id, user_id in flipped:
        await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="claim_expired")
    await db.commit()
    return len(flipped)


async def can_manage_any(db: AsyncSession, scope: Scope) -> bool:
    """Whether this scope can manage ANY roster member of its org (a filtered Qaid manages only the matching unit,
    but is still a manager). Used to answer 403 instead of an empty queue for everybody else."""
    if scope.kind == "filtered" and scope.filter_field in {"majlis", "region"}:
        return True
    if scope.source in {"superadmin", "admin_role"}:
        return await scope_manages_member(db, scope, MkaMember(org_id=scope.org_id))  # type: ignore[call-arg]
    return False


async def _in_scope(db: AsyncSession, scope: Scope, members: list[MkaMember]) -> list[MkaMember]:
    if not members:
        return []
    if scope.kind == "filtered":  # a pure per-member check
        return [m for m in members if await scope_manages_member(db, scope, m)]
    # Org-wide scopes decide per org, not per member: ask once (the admin check costs a query)
    return members if await scope_manages_member(db, scope, members[0]) else []


def _row(member: MkaMember, state: str, claim: Optional[tuple] = None) -> dict:
    row = {
        "id": member.id, "first_name": member.first_name, "last_name": member.last_name,
        "majlis": member.majlis, "region": member.region, "state": state,
    }
    if claim is not None:
        c, user = claim
        name = f"{user.first_name or ''} {user.last_name or ''}".strip() or (user.username or "")
        row["claim"] = {
            "id": c.id, "account_name": name, "account_email": user.email,
            "created_at": c.created_at.isoformat(),
            # self-claims store the reason; a claim without it (import_match mismatch, legacy) is "differs"
            "last_name_matches": c.reason == "last_name_match",
        }
    return row


async def list_members(db: AsyncSession, scope: Scope, state: str, user_id: Optional[int] = None) -> list[dict]:
    """Rows for the queue. A member with several pending claims yields one ``pending`` row per claim (same ``id``,
    different ``claim.id``). Expired claims are flipped first and never listed. ``user_id`` narrows the ``linked``
    rows to one account (the admin profile dialog's "linked member")."""
    await expire_stale(db, scope.org_id)
    out: list[dict] = []

    pending_pairs: list[tuple] = []
    if state in ("pending", "unclaimed", "all"):
        pending_pairs = list(
            (
                await db.execute(
                    select(MkaMember, MkaMemberClaim, User)
                    .join(MkaMemberClaim, MkaMemberClaim.member_id == MkaMember.id)
                    .join(User, User.id == MkaMemberClaim.user_id)
                    .where(
                        MkaMember.org_id == scope.org_id,
                        MkaMember.user_id.is_(None),  # type: ignore[union-attr]
                        MkaMember.active.is_(True),  # type: ignore[attr-defined]
                        MkaMemberClaim.status == "pending",
                        MkaMemberClaim.created_at >= cutoff(),  # type: ignore[arg-type]
                    )
                    .order_by(MkaMemberClaim.created_at, MkaMemberClaim.id)  # type: ignore[arg-type]
                )
            ).all()
        )
    allowed_pending = set()
    if pending_pairs:
        scoped = await _in_scope(db, scope, [m for m, _, _ in pending_pairs])
        allowed_pending = {m.id for m in scoped}
    has_pending = {m.id for m, _, _ in pending_pairs}  # every pending member, in scope or not (for "unclaimed")

    if state in ("pending", "all"):
        out += [_row(m, "pending", (c, u)) for m, c, u in pending_pairs if m.id in allowed_pending]

    if state in ("unclaimed", "all"):
        members = (
            await db.execute(
                select(MkaMember)
                .where(
                    MkaMember.org_id == scope.org_id,
                    MkaMember.user_id.is_(None),  # type: ignore[union-attr]
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                )
                .order_by(MkaMember.last_name, MkaMember.first_name, MkaMember.id)  # type: ignore[arg-type]
            )
        ).scalars().all()
        out += [_row(m, "unclaimed") for m in await _in_scope(db, scope, [m for m in members if m.id not in has_pending])]

    if state in ("linked", "all"):
        members = (
            await db.execute(
                select(MkaMember)
                .where(
                    MkaMember.org_id == scope.org_id,
                    MkaMember.user_id.is_not(None),  # type: ignore[union-attr]
                    *([MkaMember.user_id == user_id] if user_id is not None else []),
                )
                .order_by(MkaMember.last_name, MkaMember.first_name, MkaMember.id)  # type: ignore[arg-type]
            )
        ).scalars().all()
        out += [_row(m, "linked") for m in await _in_scope(db, scope, list(members))]
    return out


# --- weekly digest ----------------------------------------------------------------------------------------------


async def pending_claim_members(db: AsyncSession, org_id: int) -> list[MkaMember]:
    """ONE query for the whole digest run: the member behind every non-expired pending claim of the org (one entry
    per claim; read-only, nothing is expired here)."""
    return list(
        (
            await db.execute(
                select(MkaMember)
                .join(MkaMemberClaim, MkaMemberClaim.member_id == MkaMember.id)
                .where(
                    MkaMember.org_id == org_id,
                    MkaMember.user_id.is_(None),  # type: ignore[union-attr]
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                    MkaMemberClaim.status == "pending",
                    MkaMemberClaim.created_at >= cutoff(),  # type: ignore[arg-type]
                )
            )
        ).scalars().all()
    )


async def claims_waiting_for(db: AsyncSession, org_id: int, user_id: Optional[int], claim_members: list[MkaMember]) -> int:
    """How many of ``claim_members`` (from :func:`pending_claim_members`) this recipient may decide. Fails closed:
    no account, or any error resolving the scope, counts as 0 (a digest line is never worth failing a send)."""
    if not claim_members or not user_id:
        return 0
    try:
        scope = await resolve_scope(None, SimpleNamespace(id=user_id), org_id, None, db)  # type: ignore[arg-type]
        if not await can_manage_any(db, scope):
            return 0
        by_id = {m.id: m for m in claim_members}
        allowed = {m.id for m in await _in_scope(db, scope, list(by_id.values()))}
    except Exception:  # noqa: BLE001
        logger.warning("MKA digest: claim count failed for a recipient (counted as 0)", exc_info=True)
        return 0
    return sum(1 for m in claim_members if m.id in allowed)
