"""MKA fork: AMC claim paths (sign-up / profile gate) and import auto-match.

``claim_by_amc`` is the only caller-facing claim entry point. Its outcome is NEVER visible to the member: it
returns ``None`` and never raises for claim outcomes (match, mismatch, unknown, already claimed, rate limited), so
the HTTP layer can show one neutral message. Every outcome runs the same lookups.

Org: a claim only matches roster rows of ONE explicit org (sign-up passes the org it is joining) or, without one,
the org(s) the account already belongs to. No org at all -> ``claim_no_org`` (audited), nothing linked.
Rate limiting fails CLOSED: if the limiter errors there is no lookup and no link (``rate_limit_unavailable``).

A self-claim whose last name matches links PROVISIONALLY (decided 2026-12-16: "sign up and temporarily link, and
once it's confirmed it becomes a hard link"): the roster row is linked at once (``link_status='provisional'``, course
access and the profile AMC follow) and a pending claim with reason ``provisional_link`` is the Qaid's confirm item.
The Qaid confirms or rejects it; with no decision it auto-confirms after 30 days (``member_queue``). A last-name
mismatch links nothing and waits for the Qaid (``last_name_mismatch``). A member that is provisionally linked to
somebody else gets a pending ``contested_provisional`` claim (matching last name only), never a link. A confirmed
link is ``already_linked``. Verified-email automatch, a profile that already holds the AMC, a claim link, a Qaid or an
admin link confirmed.

Transactions: every audit/claim row for an outcome is added right before one commit at the end of ``claim_by_amc``
(never half-written state).
"""

import logging
from types import SimpleNamespace
from typing import Any, Optional

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.services.mka.member_link import audit, last_name_matches, link_member
from src.services.security.mka_signup_guard import mka_client_ip, mka_rate_limit_bucket
from src.services.security.rate_limiting import check_rate_limit

logger = logging.getLogger(__name__)

USER_LIMIT_PER_DAY = 5
USER_WINDOW_SECONDS = 24 * 60 * 60
IP_LIMIT_PER_HOUR = 200  # sign-ups of one mosque/event share an IP; the per-account limit is the tight one
IP_WINDOW_SECONDS = 60 * 60


def _rate_state(user_id: int, request: Optional[Request]) -> str:
    """``ok`` | ``limited`` | ``unavailable``: 5/account/day and 200/IP/hour. Fails CLOSED: a limiter error is
    ``unavailable`` (no lookup, no link). An unknown IP still gets the per-account limit."""
    try:
        allowed, _count, _retry = check_rate_limit(
            key=f"mka_claim:user:{user_id}", max_attempts=USER_LIMIT_PER_DAY, window_seconds=USER_WINDOW_SECONDS
        )
        if not allowed:
            return "limited"
        if request is not None:
            ip = mka_client_ip(request)
            if ip != "unknown":
                allowed, _count, _retry = check_rate_limit(
                    key=f"mka_claim:ip:{mka_rate_limit_bucket(ip)}",
                    max_attempts=IP_LIMIT_PER_HOUR,
                    window_seconds=IP_WINDOW_SECONDS,
                )
                if not allowed:
                    return "limited"
    except Exception:  # noqa: BLE001
        logger.warning("MKA claim rate limit unavailable (failing closed)", exc_info=True)
        return "unavailable"
    return "ok"


async def _claim_orgs(db: AsyncSession, user_id: int, org_id: Optional[int]) -> list[int]:
    if org_id is not None:
        return [org_id]
    orgs = (await db.execute(select(UserOrganization.org_id).where(UserOrganization.user_id == user_id))).scalars().all()
    return sorted(set(orgs))


async def _add_pending(
    db: AsyncSession, *, org_id: int, member_id: int, user_id: int, source: str, reason: str, amc_id: Optional[str] = None,
    revive: tuple[str, ...] = ("expired",), refresh_pending: bool = False,
) -> bool:
    """Add a pending claim for (member, user). No commit. True if added, revived or (``refresh_pending``) kept.

    An existing ``expired`` row is revived (pending again, clock restarted): the Qaid never decided it. Any other
    existing row blocks a new claim, ``rejected`` included (the Qaid already said no). ``revive`` widens the revivable
    statuses; ``refresh_pending`` keeps an already pending row, restating its reason."""
    existing = (
        await db.execute(
            select(MkaMemberClaim).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id)
        )
    ).scalars().first()
    if existing is not None:
        if existing.status == "pending" and refresh_pending:
            existing.source, existing.reason = source, reason
            db.add(existing)
            return True
        if existing.status not in revive:
            return False
        existing.status, existing.source, existing.reason = "pending", source, reason
        existing.created_at, existing.decided_by, existing.decided_at = utcnow(), None, None
        db.add(existing)
        await audit(
            db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
            action="claim_pending", reason=f"{source}: {reason} amc={amc_id} (revived)",
        )
        return True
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
        action="claim_pending", reason=f"{source}: {reason} amc={amc_id}",
    )
    return True


async def claim_by_amc(
    db: AsyncSession, request: Optional[Request], user: Any, amc_id: str, source: str, org_id: Optional[int] = None
) -> None:
    """Claim the roster row holding ``amc_id`` for ``user`` (anything with ``.id``) within ``org_id`` (default: the
    user's own org memberships). Never raises for outcomes."""
    user_id = int(user.id)
    try:
        await _claim_by_amc(db, request, user_id, amc_id, source, org_id)
    except Exception:  # noqa: BLE001 - the member sees the same neutral result whatever happens here
        logger.exception("MKA claim_by_amc failed for user %s (ignored)", user_id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            logger.exception("MKA claim_by_amc rollback failed")


async def _claim_by_amc(
    db: AsyncSession, request: Optional[Request], user_id: int, amc_id: str, source: str, org_id: Optional[int]
) -> None:
    orgs = await _claim_orgs(db, user_id, org_id)
    audit_org = orgs[0] if orgs else None

    async def note(action: str, member_id: Optional[int] = None, reason: Optional[str] = None, org: Optional[int] = None):
        target_org = org if org is not None else audit_org
        if target_org is None:
            logger.info("MKA claim %s for user %s has no org to audit under", action, user_id)
            return
        await audit(db, org_id=target_org, actor_user_id=user_id, member_id=member_id, user_id=user_id,
                    action=action, reason=f"{reason} amc={amc_id}" if reason else f"amc={amc_id}")

    state = _rate_state(user_id, request)
    if state != "ok":
        await note("rate_limited" if state == "limited" else "rate_limit_unavailable")
        await db.commit()
        return

    # Same lookups for every outcome.
    member = None
    if orgs:
        member = (
            await db.execute(
                select(MkaMember)
                .where(MkaMember.org_id.in_(orgs), MkaMember.amc_id == amc_id)  # type: ignore[attr-defined]
                .execution_options(populate_existing=True)  # the link state decides the outcome: never a stale copy
            )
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
        if member.link_status == "provisional" and last_name_matches(user_last, member.last_name):
            # Somebody else holds only a temporary link and this account matches too: the Qaid picks.
            await _add_pending(
                db, org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
                reason="contested_provisional", amc_id=amc_id,
            )
        else:
            await note("already_linked", member.id, "member already claimed", member.org_id)
    elif last_name_matches(user_last, member.last_name):
        if not await _link_provisionally(db, member, user_id, source, amc_id):
            await note("already_linked", member.id, "member already claimed", member.org_id)
    else:
        await _add_pending(
            db, org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
            reason="last_name_mismatch", amc_id=amc_id,
        )
    await db.commit()


async def _link_provisionally(db: AsyncSession, member: MkaMember, user_id: int, source: str, amc_id: str) -> bool:
    """Provisional link plus the Qaid's confirm item, atomically (``link_member`` commits the staged claim with the
    link; a refused link discards it). False when nothing was linked: the Qaid already rejected this account for this
    member, or the row was taken in the meantime."""
    member_id, org_id = int(member.id), int(member.org_id)  # type: ignore[arg-type]
    staged = await db.begin_nested()
    if not await _add_pending(
        db, org_id=org_id, member_id=member_id, user_id=user_id, source=source, reason="provisional_link",
        amc_id=amc_id, revive=("expired", "superseded"), refresh_pending=True,
    ):
        await staged.rollback()
        return False
    if await link_member(db, member_id, user_id, "signup_amc", None, provisional=True):
        return True
    await staged.rollback()
    return False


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
            select(User.id, User.email, User.last_name, User.email_verified, User.email_verified_at)
            .join(UserOrganization, UserOrganization.user_id == User.id)  # type: ignore[arg-type]
            .where(UserOrganization.org_id == org_id)
        )
    ).all()
    from src.services.users.users import inbox_proven  # lazy: the codebase's own rule for a proven inbox

    last_by_user: dict[int, str] = {uid: (last or "") for uid, _email, last, _v, _at in users}
    users_by_email: dict[str, list[int]] = {}
    unverified: set[int] = set()
    for uid, email, _last, verified, verified_at in users:
        users_by_email.setdefault((email or "").strip().lower(), []).append(uid)
        if not inbox_proven(SimpleNamespace(email_verified=verified, email_verified_at=verified_at)):
            unverified.add(uid)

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
                db, org_id=org_id, member_id=member_id, user_id=holder, source="import_match",
                reason="last_name_mismatch", amc_id=amc_id,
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
        if uid in unverified:
            # An unproven inbox is not proof of identity: a Qaid decides.
            if await _add_pending(
                db, org_id=org_id, member_id=member_id, user_id=uid, source="import_match",
                reason="email_unverified", amc_id=amc_id,
            ):
                counts["pending"] += 1
            continue
        stored = profile_amc.get(uid)
        if stored and stored != amc_id:
            # The account already declared a different AMC ID: the email alone is not enough proof.
            if await _add_pending(
                db, org_id=org_id, member_id=member_id, user_id=uid, source="import_match", reason="amc_conflict", amc_id=amc_id
            ):
                counts["pending"] += 1
            continue
        if await link_member(db, member_id, uid, "import_match", None):
            counts["linked_by_email"] += 1
            taken_users.add(uid)

    await db.commit()
    return counts
