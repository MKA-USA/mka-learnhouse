"""MKA fork: AMC claim paths (sign-up / profile gate) and import auto-match.

``claim_by_amc`` is the only caller-facing claim entry point. Its outcome is NEVER visible to the member: it
returns ``None`` and never raises for claim outcomes (match, mismatch, unknown, already claimed, rate limited), so
the HTTP layer can show one neutral message. Every outcome runs the same lookups.

Org: a claim only matches roster rows of the org(s) the account belongs to. At email/password sign-up the org link is
created AFTER the profile save (``save_signup_profile`` runs first, in upstream code we do not edit), so an account
with no membership yet falls back to the single org that has a roster; with zero or several such orgs the claim
is recorded as ``no_org`` and nothing is linked.

Transactions: ``link_member`` commits on success and leaves the session untouched on ``False``, so every audit/claim
row for an outcome is added right before one commit at the end of ``claim_by_amc`` (never half-written state).
"""

import logging
from typing import Any, Optional

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaim
from src.db.mka_user_profile import MkaUserProfile
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.services.mka.member_link import audit, last_name_matches, link_member
from src.services.security.mka_signup_guard import mka_client_ip, mka_rate_limit_bucket
from src.services.security.rate_limiting import check_rate_limit

logger = logging.getLogger(__name__)

USER_LIMIT_PER_DAY = 5
USER_WINDOW_SECONDS = 24 * 60 * 60
IP_LIMIT_PER_HOUR = 20
IP_WINDOW_SECONDS = 60 * 60


def _rate_limited(user_id: int, request: Optional[Request]) -> bool:
    """True when this attempt exceeds 5/account/day or 20/IP/hour. Fails OPEN without Redis. With no request
    (sign-up hook) only the account limit applies; the sign-up guard already limits that route per IP."""
    try:
        allowed, _count, _retry = check_rate_limit(
            key=f"mka_claim:user:{user_id}", max_attempts=USER_LIMIT_PER_DAY, window_seconds=USER_WINDOW_SECONDS
        )
        if not allowed:
            return True
        if request is not None:
            ip = mka_client_ip(request)
            if ip != "unknown":
                allowed, _count, _retry = check_rate_limit(
                    key=f"mka_claim:ip:{mka_rate_limit_bucket(ip)}",
                    max_attempts=IP_LIMIT_PER_HOUR,
                    window_seconds=IP_WINDOW_SECONDS,
                )
                if not allowed:
                    return True
    except Exception:  # noqa: BLE001
        logger.warning("MKA claim rate limit unavailable (failing open)", exc_info=True)
    return False


async def _claim_orgs(db: AsyncSession, user_id: int) -> list[int]:
    orgs = list(
        (await db.execute(select(UserOrganization.org_id).where(UserOrganization.user_id == user_id))).scalars().all()
    )
    if orgs:
        return sorted(set(orgs))
    roster_orgs = list((await db.execute(select(MkaMember.org_id).distinct())).scalars().all())
    return roster_orgs if len(roster_orgs) == 1 else []


async def _add_pending(
    db: AsyncSession, *, org_id: int, member_id: int, user_id: int, source: str, reason: str
) -> bool:
    """Add a pending claim unless ANY claim row already exists for (member, user). No commit. True if added."""
    existing = (
        await db.execute(
            select(MkaMemberClaim.id).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id)
        )
    ).first()
    if existing is not None:
        return False
    try:
        async with db.begin_nested():
            db.add(
                MkaMemberClaim(
                    org_id=org_id, member_id=member_id, user_id=user_id, source=source, status="pending", reason=reason
                )
            )
    except IntegrityError:  # concurrent duplicate
        return False
    await audit(
        db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
        action="claim_pending", reason=f"{source}: {reason}",
    )
    return True


async def claim_by_amc(db: AsyncSession, request: Optional[Request], user: Any, amc_id: str, source: str) -> None:
    """Claim the roster row holding ``amc_id`` for ``user`` (anything with ``.id``). Never raises for outcomes."""
    user_id = int(user.id)
    try:
        await _claim_by_amc(db, request, user_id, amc_id, source)
    except Exception:  # noqa: BLE001 - the member sees the same neutral result whatever happens here
        logger.exception("MKA claim_by_amc failed for user %s (ignored)", user_id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            logger.exception("MKA claim_by_amc rollback failed")


async def _claim_by_amc(db: AsyncSession, request: Optional[Request], user_id: int, amc_id: str, source: str) -> None:
    orgs = await _claim_orgs(db, user_id)
    audit_org = orgs[0] if orgs else None

    async def note(action: str, member_id: Optional[int] = None, reason: Optional[str] = None, org: Optional[int] = None):
        org_id = org if org is not None else audit_org
        if org_id is None:
            logger.info("MKA claim %s for user %s has no org to audit under", action, user_id)
            return
        await audit(db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
                    action=action, reason=reason)

    if _rate_limited(user_id, request):
        await note("rate_limited")
        await db.commit()
        return

    # Same lookups for every outcome.
    member = None
    if orgs:
        member = (
            await db.execute(select(MkaMember).where(MkaMember.org_id.in_(orgs), MkaMember.amc_id == amc_id))  # type: ignore[attr-defined]
        ).scalars().first()
    user_last = (await db.execute(select(User.last_name).where(User.id == user_id))).scalar_one_or_none() or ""
    own_row = (await db.execute(select(MkaMember.id).where(MkaMember.user_id == user_id))).first()

    if not orgs:
        await note("claim_no_org")
    elif own_row is not None:
        await note("already_linked", member.id if member else None, "account already linked")
    elif member is None or not member.active:
        await note("unknown_amc", member.id if member else None, "inactive" if member else None)
    elif member.user_id is not None:
        await note("already_linked", member.id, "member already claimed", member.org_id)
    else:
        member_id, member_org = member.id, member.org_id
        if last_name_matches(user_last, member.last_name):
            if await link_member(db, member_id, user_id, "signup_amc", user_id):
                return  # link_member committed and audited
            await note("already_linked", member_id, "lost race", member_org)
        else:
            await _add_pending(
                db, org_id=member_org, member_id=member_id, user_id=user_id, source=source, reason="last_name_mismatch"
            )
    await db.commit()


# --- import auto-match ------------------------------------------------------------------------------------------


async def automatch(db: AsyncSession, org_id: int) -> dict:
    """Match unlinked active roster rows to existing accounts of this org (spec "Path 1").

    1. A profile holds the member's AMC ID: last name matches -> link (import_match), else pending claim.
    2. ``sf_email`` equals exactly one account's email AND no other active member shares that ``sf_email`` -> link.
       If that account's profile holds a DIFFERENT AMC ID, never auto-link: pending claim instead.
    Accounts that already hold a roster row are skipped. Returns counts; ``pending`` counts newly created claims.
    """
    counts = {"linked_by_amc": 0, "linked_by_email": 0, "pending": 0, "skipped_shared_email": 0}

    members = [
        (m.id, m.amc_id, m.last_name, (m.sf_email or "").strip().lower())
        for m in (
            await db.execute(
                select(MkaMember).where(MkaMember.org_id == org_id, MkaMember.active.is_(True), MkaMember.user_id.is_(None))  # type: ignore[attr-defined,union-attr]
            )
        ).scalars().all()
    ]
    if not members:
        return counts

    email_share = dict(
        (
            await db.execute(
                select(func.lower(MkaMember.sf_email), func.count())
                .where(MkaMember.org_id == org_id, MkaMember.active.is_(True), MkaMember.sf_email.is_not(None))  # type: ignore[attr-defined,union-attr]
                .group_by(func.lower(MkaMember.sf_email))
            )
        ).all()
    )
    taken_users = set(
        (await db.execute(select(MkaMember.user_id).where(MkaMember.org_id == org_id, MkaMember.user_id.is_not(None))))  # type: ignore[union-attr]
        .scalars()
        .all()
    )

    users = (
        await db.execute(
            select(User.id, User.email, User.last_name)
            .join(UserOrganization, UserOrganization.user_id == User.id)  # type: ignore[arg-type]
            .where(UserOrganization.org_id == org_id)
        )
    ).all()
    last_by_user: dict[int, str] = {uid: (last or "") for uid, _email, last in users}
    users_by_email: dict[str, list[int]] = {}
    for uid, email, _last in users:
        users_by_email.setdefault((email or "").strip().lower(), []).append(uid)

    profile_amc: dict[int, Optional[str]] = {
        uid: amc
        for uid, amc in (
            await db.execute(
                select(MkaUserProfile.user_id, MkaUserProfile.amc_id).where(MkaUserProfile.user_id.in_(list(last_by_user)))  # type: ignore[attr-defined]
            )
        ).all()
    } if last_by_user else {}
    user_by_amc = {amc: uid for uid, amc in profile_amc.items() if amc}

    for member_id, amc_id, last_name, email in members:
        holder = user_by_amc.get(amc_id) if amc_id else None
        if holder is not None:
            if holder in taken_users:
                continue
            if last_name_matches(last_by_user.get(holder, ""), last_name):
                if await link_member(db, member_id, holder, "import_match", None):
                    counts["linked_by_amc"] += 1
                    taken_users.add(holder)
            elif await _add_pending(
                db, org_id=org_id, member_id=member_id, user_id=holder, source="import_match", reason="last_name_mismatch"
            ):
                counts["pending"] += 1
            continue

        candidates = users_by_email.get(email, []) if email else []
        if len(candidates) != 1:
            continue
        if email_share.get(email, 0) > 1:
            counts["skipped_shared_email"] += 1
            continue
        uid = candidates[0]
        if uid in taken_users:
            continue
        stored = profile_amc.get(uid)
        if stored and stored != amc_id:
            # The account already declared a different AMC ID: the email alone is not enough proof.
            if await _add_pending(
                db, org_id=org_id, member_id=member_id, user_id=uid, source="import_match", reason="amc_conflict"
            ):
                counts["pending"] += 1
            continue
        if await link_member(db, member_id, uid, "import_match", None):
            counts["linked_by_email"] += 1
            taken_users.add(uid)

    await db.commit()
    return counts
