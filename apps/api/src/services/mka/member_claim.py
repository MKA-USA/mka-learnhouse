"""MKA fork: AMC claim paths (sign-up / profile gate) and import auto-match.

``claim_by_amc`` is the only caller-facing claim entry point. Its outcome is NEVER visible to the member: it
returns ``None`` and never raises for claim outcomes (match, mismatch, unknown, already claimed, rate limited), so
the HTTP layer can show one neutral message. Every outcome runs the same lookups.

Org: a claim only matches roster rows of ONE explicit org (sign-up passes the org it is joining) or, without one,
the org(s) the account already belongs to. No org at all -> ``claim_no_org`` (audited), nothing linked.
Rate limiting fails CLOSED: if the limiter errors there is no lookup and no link (``rate_limit_unavailable``).

Proving the roster email (decided 2026-12-17: "same email and member ID, then they verify the account creation"),
for an active member that is unlinked or only provisionally linked (``_claim_by_amc``):

* (a) the account's email is inbox-proven AND equals the roster ``sf_email`` (case-insensitive): a CONFIRMED link, no
  Qaid step. A provisional holder is displaced (unlinked, its ``provisional_link`` claim superseded, audit
  ``provisional_displaced``).
* (b) inbox-proven, last name matches, the roster has a DIFFERENT ``sf_email``: a PROVISIONAL link plus an ownership
  email to the roster address (``member_ownership``): the owner confirms or rejects it.
* (c) the account's inbox is NOT proven: a pending claim ``email_unverified``, no link; once the user verifies, the
  next claim attempt (the profile gate resubmits the AMC ID) re-evaluates it.
* (d) the roster has no ``sf_email``, the account is proven and the last name matches: provisional link, the Qaid
  confirms (decision 2026-12-16).
* (e) last name mismatch (and not (a)): a pending ``last_name_mismatch`` claim, no link.
* A member provisionally held by somebody else, without (a): a pending ``contested_provisional`` claim whatever the
  last name (the Qaid judges); never a link. Only an inbox-proven account may contest (an unproven one is audited
  only, so nobody can stall an auto-confirm with throwaway accounts).
* A confirmed link is ``already_linked``. An account already rejected for the member (a Qaid, the roster-email owner
  or an unlink) never links or contests again; an admin link still works.
Verified-email automatch, a profile that already holds the AMC, a claim link, a Qaid or an admin link confirmed.

Transactions: every audit/claim row for an outcome is added right before one commit at the end of ``claim_by_amc``
(never half-written state).
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, Optional

from fastapi import Request
from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.security.org_auth import get_user_org
from src.services.mka.member_link import (
    audit,
    blocked_claim,
    email_is_shared,
    last_name_matches,
    link_member,
    mask_amc,
    resync_groups,
    unlink_in_transaction,
)
from src.services.mka.member_office import OFFICE_ACCOUNT_REASON, is_office_account, office_user_ids
from src.services.security.mka_signup_guard import mka_client_ip, mka_rate_limit_bucket
from src.services.security.rate_limiting import check_rate_limit
from src.services.users.users import inbox_proven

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
            was = existing.reason
            existing.source, existing.reason = source, reason
            db.add(existing)
            if reason == "contested_provisional" and was != reason:  # e.g. an unverified claim retried once verified
                await audit(
                    db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
                    action="claim_contested", reason=f"was {was} amc={mask_amc(amc_id)}",
                )
            return True
        if existing.status not in revive:
            return False
        existing.status, existing.source, existing.reason = "pending", source, reason
        existing.created_at, existing.decided_by, existing.decided_at = utcnow(), None, None
        db.add(existing)
        await audit(
            db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
            action="claim_pending", reason=f"{source}: {reason} amc={mask_amc(amc_id)} (revived)",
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
        action="claim_pending", reason=f"{source}: {reason} amc={mask_amc(amc_id)}",
    )
    return True


async def claim_by_amc(
    db: AsyncSession, request: Optional[Request], user: Any, amc_id: str, source: str, org_id: Optional[int] = None
) -> Optional[str]:
    """Claim the roster row holding ``amc_id`` for ``user`` (anything with ``.id``) within ``org_id`` (default: the
    user's own org memberships). Never raises for outcomes.

    Returns ``"office_account"`` when the account is an office account (no lookup, no link, no claim; the same answer
    whatever the AMC ID), otherwise ``None`` (every other outcome is neutral)."""
    user_id = int(user.id)
    try:
        return await _claim_by_amc(db, request, user_id, amc_id, source, org_id)
    except Exception:  # noqa: BLE001 - the member sees the same neutral result whatever happens here
        logger.exception("MKA claim_by_amc failed for user %s (ignored)", user_id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            logger.exception("MKA claim_by_amc rollback failed")
    return None


async def _claim_by_amc(
    db: AsyncSession, request: Optional[Request], user_id: int, amc_id: str, source: str, org_id: Optional[int]
) -> Optional[str]:
    orgs = await _claim_orgs(db, user_id, org_id)
    audit_org = orgs[0] if orgs else None

    async def note(action: str, member_id: Optional[int] = None, reason: Optional[str] = None, org: Optional[int] = None):
        target_org = org if org is not None else audit_org
        if target_org is None:
            logger.info("MKA claim %s for user %s has no org to audit under", action, user_id)
            return
        await audit(db, org_id=target_org, actor_user_id=user_id, member_id=member_id, user_id=user_id,
                    action=action, reason=f"{reason} amc={mask_amc(amc_id)}" if reason else f"amc={mask_amc(amc_id)}")

    state = _rate_state(user_id, request)
    if state != "ok":
        await note("rate_limited" if state == "limited" else "rate_limit_unavailable")
        await db.commit()
        return None

    if await is_office_account(db, user_id):
        # Before ANY roster lookup: the answer cannot depend on the AMC ID (no oracle), nothing is linked or queued.
        await note("claim_refused", None, OFFICE_ACCOUNT_REASON)
        await db.commit()
        return OFFICE_ACCOUNT_REASON

    # Same lookups for every outcome.
    member = None
    if orgs:
        member = (
            await db.execute(
                select(MkaMember)
                .where(MkaMember.org_id.in_(orgs), MkaMember.amc_id == amc_id)  # type: ignore[attr-defined]
                # Locked like every Qaid decision (member row first): a claim cannot slip a contest in between a Qaid's
                # "no contest" check and the confirmation, and the link state read here is never a stale copy.
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
    user = (
        await db.execute(select(User).where(User.id == user_id).execution_options(populate_existing=True))
    ).scalars().first()
    user_last = (user.last_name if user is not None else "") or ""
    proven = user is not None and inbox_proven(user)
    own_row = (await db.execute(select(MkaMember.id).where(MkaMember.user_id == user_id))).first()
    email_match = bool(proven and member is not None and _same_email(user.email, member.sf_email))  # type: ignore[union-attr]
    if email_match and await email_is_shared(db, member.org_id, member.sf_email):  # type: ignore[union-attr]
        # A roster email held by several members (a family inbox) says nothing about which member this account is:
        # no confirmed link, no displacement; the provisional / Qaid path decides.
        email_match = False
    if email_match and await get_user_org(user_id, member.org_id, db) is None:  # type: ignore[union-attr]
        # Sign-up: the org join has not happened yet. No hard link for an account outside the member's org (review
        # M7); it falls through to the provisional path, which waits for the Qaid (whose confirm checks the org).
        email_match = False
    send_ownership_for: Optional[int] = None

    if not orgs:
        await note("claim_no_org")
    elif own_row is not None:
        await note("already_linked", member.id if member else None, "account already linked")
    elif member is None or not member.active:
        await note("unknown_amc", member.id if member else None, "inactive" if member else None)
    elif await blocked_claim(db, int(member.id), user_id, hard_only=True) or (
        not email_match and await blocked_claim(db, int(member.id), user_id)  # type: ignore[arg-type]
    ):
        # Qaid rejections and admin unlinks are hard blocks. Only an ``owner_rejected`` row yields to a rule-(a) proof
        # (the account now proves the roster inbox itself).
        await note("claim_blocked", member.id, "account was rejected for this member", member.org_id)
    elif member.user_id is not None:
        if member.link_status != "provisional":
            await note("already_linked", member.id, "member already claimed", member.org_id)
        elif not proven:
            await note("email_unverified", member.id, "cannot contest a provisional link", member.org_id)
        elif email_match:
            if not await _displace_provisional(db, member, user_id, source, amc_id):
                await note("already_linked", member.id, "member already claimed", member.org_id)
        else:
            # Somebody else holds only a temporary link: the Qaid picks, whatever this account's last name is.
            await _add_pending(
                db, org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
                reason="contested_provisional", amc_id=amc_id, refresh_pending=True,
            )
    elif not proven:
        await _add_pending(
            db, org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
            reason="email_unverified", amc_id=amc_id,
        )
    elif email_match:
        if not await _link_confirmed_by_email(db, member, user_id, source, amc_id):
            await note("already_linked", member.id, "member already claimed", member.org_id)
    elif last_name_matches(user_last, member.last_name):
        if await _link_provisionally(db, member, user_id, source, amc_id):
            if await _owner_may_be_emailed(db, member, user.email):  # type: ignore[union-attr]
                send_ownership_for = int(member.id)  # type: ignore[arg-type]
        else:
            await note("already_linked", member.id, "member already claimed", member.org_id)
    else:
        await _add_pending(
            db, org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
            reason="last_name_mismatch", amc_id=amc_id,
        )
    await db.commit()

    if send_ownership_for is not None:  # after the commit; sent AFTER the response so every outcome answers as fast
        _schedule_ownership_email(db, request, send_ownership_for, user_id)
    return None


def _same_email(a: Optional[str], b: Optional[str]) -> bool:
    left, right = (a or "").strip().lower(), (b or "").strip().lower()
    return bool(left) and left == right


_background: set = set()  # strong references: a task nobody holds can be garbage-collected mid-flight


def _schedule_ownership_email(db: AsyncSession, request: Optional[Request], member_id: int, user_id: int) -> None:
    """Send the ownership email in a background task with its OWN session, so the claim answers as fast as every other
    outcome (no timing oracle for "the roster has a different email") and a mail problem never touches the claim."""
    bind = db.bind
    try:
        task = asyncio.get_running_loop().create_task(_send_ownership_email(bind, request, member_id, user_id))
    except RuntimeError:  # no running loop (cannot happen in the API): nothing to schedule
        logger.warning("MKA ownership email not scheduled for member %s: no event loop", member_id)
        return
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _send_ownership_email(bind, request: Optional[Request], member_id: int, user_id: int) -> None:
    from src.services.mka import member_ownership  # lazy: it imports this module's neighbours

    try:
        async with AsyncSession(bind=bind, expire_on_commit=False) as own_db:
            await member_ownership.send_ownership_email(own_db, request, member_id, user_id)
    except Exception:  # noqa: BLE001 - the claim already succeeded; the Qaid can still confirm
        logger.exception("MKA ownership email failed for member %s (ignored)", member_id)


async def _link_confirmed_by_email(db: AsyncSession, member: MkaMember, user_id: int, source: str, amc_id: str) -> bool:
    """Rule (a) on an UNLINKED member: the account proved the roster email, so the link is confirmed at once. The
    account's own pending claim (e.g. an earlier ``email_unverified`` one) is approved in the same commit."""
    member_id, org_id = int(member.id), int(member.org_id)  # type: ignore[arg-type]
    staged = await db.begin_nested()
    approved = await db.execute(
        update(MkaMemberClaim)
        .where(
            MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id,
            or_(
                MkaMemberClaim.status == "pending",
                and_(MkaMemberClaim.status == "rejected", MkaMemberClaim.reason == "owner_rejected"),
            ),
        )
        .values(status="approved", decided_at=utcnow(), decided_by=None, reason="email_confirmed")
    )
    if approved.rowcount:
        await audit(
            db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
            action="claim_approved", reason="roster email proven",
        )
    if await link_member(db, member_id, user_id, "signup_amc", None):  # confirmed; commits
        return True
    await staged.rollback()
    return False


async def _displace_provisional(db: AsyncSession, member: MkaMember, user_id: int, source: str, amc_id: str) -> bool:
    """Rule (a) on a member only PROVISIONALLY held by somebody else: unlink the holder (their ``provisional_link``
    claim is superseded, ``provisional_displaced`` audited) and link the email-proven account, confirmed, in ONE
    commit. False (nothing changed) when the member changed under us."""
    member_id, org_id, holder = int(member.id), int(member.org_id), member.user_id  # type: ignore[arg-type]
    staged = await db.begin_nested()
    now = utcnow()
    await db.execute(
        update(MkaMemberClaim)
        .where(
            MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == holder,
            MkaMemberClaim.status == "pending", MkaMemberClaim.reason == "provisional_link",
        )
        .values(status="superseded", decided_at=now, decided_by=None)
    )
    if await unlink_in_transaction(db, member_id, None, only_provisional_holder=holder) != "unlinked":
        await staged.rollback()
        return False
    await db.execute(
        update(MkaMemberClaim)
        .where(
            MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id,
            or_(
                MkaMemberClaim.status == "pending",
                and_(MkaMemberClaim.status == "rejected", MkaMemberClaim.reason == "owner_rejected"),
            ),
        )
        .values(status="approved", decided_at=now, decided_by=None, reason="email_confirmed")
    )
    await audit(
        db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=holder,
        action="provisional_displaced", reason=f"replaced by account {user_id} that proved the roster email",
    )
    if await link_member(db, member_id, user_id, "signup_amc", None):  # confirmed; commits the whole swap
        await resync_groups(db, holder)
        return True
    await staged.rollback()  # the holder keeps the member
    return False


async def _owner_may_be_emailed(db: AsyncSession, member: MkaMember, account_email: Optional[str]) -> bool:
    """The ownership email goes only to a roster address that is NOT the claimant's own and NOT a shared family inbox
    (whoever holds a shared inbox proves nothing about which member it is): otherwise only the Qaid confirms."""
    roster_email = (member.sf_email or "").strip()
    return (
        bool(roster_email)
        and not _same_email(account_email, roster_email)
        and not await email_is_shared(db, int(member.org_id), roster_email)  # type: ignore[arg-type]
    )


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
    account_email = (await db.get(User, user_id)).email  # type: ignore[union-attr]
    notice = "required" if await _owner_may_be_emailed(db, member, account_email) else None
    if await link_member(db, member_id, user_id, "signup_amc", None, provisional=True, owner_notice=notice):
        return True
    await staged.rollback()
    return False


# --- import auto-match ------------------------------------------------------------------------------------------


async def _link_import_match(db: AsyncSession, member_id: int, user_id: int, org_id: int) -> bool:
    """A confirmed ``import_match`` link. The account's OWN pending claim on this member is approved in the same
    commit, so it does not linger undecided on a confirmed member (the queue and digest skip confirmed members, where
    nobody could ever decide it)."""
    staged = await db.begin_nested()
    approved = await db.execute(
        update(MkaMemberClaim)
        .where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id, MkaMemberClaim.status == "pending")
        .values(status="approved", decided_at=utcnow(), decided_by=None, reason="import_match")
    )
    if approved.rowcount:
        await audit(
            db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
            action="claim_approved", reason="import match",
        )
    if await link_member(db, member_id, user_id, "import_match", None):  # confirmed; commits
        return True
    await staged.rollback()
    return False


async def automatch(db: AsyncSession, org_id: int) -> dict:
    """Match unlinked active roster rows to existing accounts of this org (spec "Path 1").

    1. A profile holds the member's AMC ID: last name matches -> link (import_match), else pending claim.
    2. ``sf_email`` equals exactly one account's email AND no other active member shares that ``sf_email`` -> link.
       If that account's profile holds a DIFFERENT AMC ID, never auto-link: pending claim instead.
    Accounts that already hold a roster row are skipped. Returns counts; ``pending`` counts newly created claims.
    """
    counts = {"linked_by_amc": 0, "linked_by_email": 0, "pending": 0, "skipped_shared_email": 0, "displaced_provisional": 0,
              "skipped_office_account": 0}

    members = [
        (m.id, m.amc_id, m.last_name, (m.sf_email or "").strip().lower())
        for m in (
            await db.execute(
                select(MkaMember).where(MkaMember.org_id == org_id, MkaMember.active.is_(True), MkaMember.user_id.is_(None))  # type: ignore[attr-defined,union-attr]
            )
        ).scalars().all()
    ]
    provisional_rows = [
        (m.id, m.amc_id, m.user_id, (m.sf_email or "").strip().lower())
        for m in (
            await db.execute(
                select(MkaMember).where(
                    MkaMember.org_id == org_id, MkaMember.active.is_(True), MkaMember.link_status == "provisional",  # type: ignore[attr-defined]
                    MkaMember.user_id.is_not(None), MkaMember.sf_email.is_not(None),  # type: ignore[union-attr,attr-defined]
                )
            )
        ).scalars().all()
    ]
    if not members and not provisional_rows:
        return counts

    email_share = dict(
        (
            await db.execute(
                select(func.lower(func.trim(MkaMember.sf_email)), func.count())
                .where(MkaMember.org_id == org_id, MkaMember.active.is_(True), MkaMember.sf_email.is_not(None))  # type: ignore[attr-defined,union-attr]
                .group_by(func.lower(func.trim(MkaMember.sf_email)))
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
    office = await office_user_ids(db, list(last_by_user))  # membership never sits on an office account

    for member_id, amc_id, last_name, email in members:
        holder = user_by_amc.get(amc_id) if amc_id else None
        if holder is not None:
            if holder in office:
                counts["skipped_office_account"] += 1
                continue
            if holder in taken_users or await blocked_claim(db, member_id, holder):
                continue
            if last_name_matches(last_by_user.get(holder, ""), last_name):
                if await _link_import_match(db, member_id, holder, org_id):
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
        if uid in office:
            counts["skipped_office_account"] += 1
            continue
        if uid in taken_users or await blocked_claim(db, member_id, uid, hard_only=True):
            continue  # a Qaid rejection or an admin unlink is never undone by an import match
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
        if await _link_import_match(db, member_id, uid, org_id):
            counts["linked_by_email"] += 1
            taken_users.add(uid)

    # A roster email that matches a VERIFIED account other than the provisional holder is rule (a) of the self-claim:
    # the holder is displaced and the proven account is linked, confirmed (audited ``provisional_displaced``).
    for member_id, amc_id, holder, email in provisional_rows:
        candidates = users_by_email.get(email, []) if email else []
        if len(candidates) != 1 or email_share.get(email, 0) > 1:
            continue
        uid = candidates[0]
        if uid in office:
            counts["skipped_office_account"] += 1
            continue
        if uid == holder or uid in taken_users or uid in unverified or await blocked_claim(db, member_id, uid, hard_only=True):
            continue  # (a proof overrides an earlier block, so blocked_claim is not consulted; shared emails skipped above)
        stored = profile_amc.get(uid)
        if stored and stored != amc_id:
            continue
        member = await db.get(MkaMember, member_id, populate_existing=True)
        if member is not None and await _displace_provisional(db, member, uid, "import_match", amc_id or ""):
            counts["displaced_provisional"] += 1
            taken_users.add(uid)

    await db.commit()
    return counts
