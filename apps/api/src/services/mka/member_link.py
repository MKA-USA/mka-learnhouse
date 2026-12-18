"""MKA fork: member linking (the ONLY writer of roster links and of ``mka_user_profile.amc_id``).

``link_member`` ties one roster row (``mka_member``) to one account. Every path (import auto-match, sign-up /
profile-gate self-claim (provisional), Qaid-pushed claim link, Qaid approval, admin) goes through it. The winner of a race is decided by one
conditional ``UPDATE ... WHERE user_id IS NULL`` (no read-then-write); losers change nothing.

Every link carries ``link_status``: ``confirmed`` (import match, claim link, Qaid, admin) or ``provisional`` (a
self-claim whose last name matched: it works at once and auto-confirms after ``PROVISIONAL_DAYS`` unless a Qaid
rejects it first). ``unlink_member`` clears both ``link_status`` and ``provisional_until``.

Helpers never commit unless stated; ``link_member`` / ``unlink_member`` / ``apply_member_to_profile`` own their
transaction. Group sync is NOT done by ``apply_member_to_profile`` (the import syncs once per user afterwards).
"""

import logging
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import PROVISIONAL_DAYS, MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.services.mka.member_office import OfficeAccountError, is_office_account
from src.services.users.mka_profile import region_for, sync_member_groups_after_save

logger = logging.getLogger(__name__)

PROVISIONAL_REASON = "provisional_link"  # claim reason: the member is linked provisionally to the claimant
CONTESTED_REASON = "contested_provisional"  # claim reason: the member is provisionally linked to somebody else

# Roster stores Salesforce's "khuddam"; the profile enum is khadim | tifl.
_TANZEEM_TO_PROFILE = {"khuddam": "khadim", "khadim": "khadim"}


def profile_tanzeem(member_tanzeem: str) -> str:
    return _TANZEEM_TO_PROFILE.get((member_tanzeem or "").strip().casefold(), "khadim")


def _name_words(name: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", name or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    folded = re.sub(r"[.'\u2019]", "", stripped.casefold())  # O’Brien == O'Brien, "Ahmad." == "Ahmad"
    return re.sub(r"[\s\-]+", " ", folded).split()


def last_name_matches(a: str, b: str) -> bool:
    """Full-name equality after normalising: casefold, strip, collapse whitespace, strip diacritics (NFKD) and fold
    ``.``/``'``/hyphens. NO suffix, substring or token-subset rule: "Khan" does not match "Ali Khan" (security review M2:
    the account's last name is typed by the account holder). Empty never matches."""
    wa, wb = _name_words(a), _name_words(b)
    return bool(wa) and bool(wb) and wa == wb


async def _proven_users(db: AsyncSession, user_ids: list[int]) -> set[int]:
    """Ids among ``user_ids`` whose email inbox is proven (``inbox_proven``)."""
    if not user_ids:
        return set()
    from src.db.users import User  # lazy
    from src.services.users.users import inbox_proven

    rows = (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()  # type: ignore[attr-defined]
    return {u.id for u in rows if inbox_proven(u)}


async def email_is_shared(db: AsyncSession, org_id: int, email: Optional[str]) -> bool:
    """More than one ACTIVE roster member of the org holds this ``sf_email`` (lower-cased, trimmed): a shared family
    inbox proves nothing about WHICH member the account is, so email rule (a) never applies to it."""
    value = (email or "").strip().lower()
    if not value:
        return False
    from sqlalchemy import func

    count = (
        await db.execute(
            select(func.count()).select_from(MkaMember).where(
                MkaMember.org_id == org_id, MkaMember.active.is_(True),  # type: ignore[attr-defined]
                func.lower(func.trim(MkaMember.sf_email)) == value,
            )
        )
    ).scalar_one()
    return int(count) > 1


def mask_amc(value: Optional[str]) -> str:
    """Audit/log form of an AMC ID: ``***`` + its last 2 characters (2 or fewer: just ``***``; none: ``none``).

    A typed AMC ID (a wrong guess included) is personal data the audit trail does not need. AMC IDs are about 5
    digits, so keeping 4 would leave 10 candidates (security review L1); 2 keeps two attempts roughly comparable
    without narrowing a real ID. Never a hash (a short numeric ID would be trivially reversible)."""
    if value is None:
        return "none"
    text = str(value).strip()
    return f"***{text[-2:]}" if len(text) > 2 else "***"


async def audit(
    db: AsyncSession,
    *,
    org_id: int,
    actor_user_id: Optional[int],
    member_id: Optional[int],
    user_id: Optional[int],
    action: str,
    reason: Optional[str] = None,
) -> None:
    """Add an audit row to the caller's transaction (no commit)."""
    db.add(
        MkaMemberAudit(
            org_id=org_id,
            actor_user_id=actor_user_id,
            member_id=member_id,
            user_id=user_id,
            action=action,
            reason=reason,
        )
    )


async def _write_profile(db: AsyncSession, member: MkaMember, user_id: int, actor_user_id: Optional[int]) -> None:
    """Roster values onto the user's profile (no commit). If another profile holds the AMC ID, the roster wins:
    clear it there and audit ``amc_reassigned``."""
    if member.amc_id:
        others = (
            await db.execute(
                select(MkaUserProfile).where(
                    MkaUserProfile.amc_id == member.amc_id, MkaUserProfile.user_id != user_id  # type: ignore[arg-type]
                )
            )
        ).scalars().all()
        for other in others:
            other.amc_id = None
            other.updated_at = str(datetime.now())
            db.add(other)
            await audit(
                db, org_id=member.org_id, actor_user_id=actor_user_id, member_id=member.id,
                user_id=other.user_id, action="amc_reassigned", reason=f"amc {mask_amc(member.amc_id)} moved to user {user_id}",
            )
        if others:
            await db.flush()  # free the unique index before the new holder writes it

    now = str(datetime.now())
    profile = (
        await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == user_id))  # type: ignore[arg-type]
    ).scalars().first()
    try:
        region: Optional[str] = region_for(member.majlis)
    except KeyError:
        # A stored roster majlis the code no longer maps (a renamed/merged majlis): never fail the confirmation over it.
        # Keep the profile's current majlis/region, still write AMC + tanzeem, and leave a trail for the Qaid.
        region = None
        await audit(
            db, org_id=member.org_id, actor_user_id=actor_user_id, member_id=member.id, user_id=user_id,
            action="confirm_unknown_majlis", reason="roster majlis is not in the region map; profile majlis/region kept",
        )
        if profile is None:
            return  # a profile row needs a majlis and a region: the member fills it in, nothing else to write
    if profile is None:
        profile = MkaUserProfile(user_id=user_id, created_at=now, majlis=member.majlis, region=region)  # type: ignore[arg-type]
    if region is not None:
        profile.majlis = member.majlis
        profile.region = region
    profile.tanzeem = profile_tanzeem(member.tanzeem)
    profile.amc_id = member.amc_id
    profile.updated_at = now
    db.add(profile)
    await db.flush()


async def apply_member_to_profile(db: AsyncSession, member: MkaMember, user_id: int) -> None:
    """Import hook: push a linked member's current roster values to the profile and commit. No group sync here."""
    if member.link_status == "provisional":  # M2: roster values land only once the link is confirmed
        return
    await _write_profile(db, member, user_id, actor_user_id=None)
    await db.commit()


async def apply_confirmed_values(db: AsyncSession, member_id: int, actor_user_id: Optional[int] = None) -> Optional[int]:
    """A provisional link is being confirmed (Qaid, ownership email or the 30-day clock): put the roster values on the
    holder's profile INSIDE the caller's transaction, so the confirmation and the values commit together or not at
    all (a failure propagates and the caller's rollback keeps the link provisional and any token usable). No commit.
    The caller has already flipped ``link_status`` to ``confirmed`` (that UPDATE also holds the member row lock until
    the commit, so a concurrent unlink/relink cannot move the holder under this write). Returns the holder's user id,
    for the post-commit group sync (:func:`resync_groups`), or ``None`` when there is nothing to apply."""
    # plain column values, not an ORM instance: nothing is added to the caller's identity map for its commit to expire
    row = (
        await db.execute(
            select(MkaMember.id, MkaMember.org_id, MkaMember.user_id, MkaMember.link_status, MkaMember.amc_id,
                   MkaMember.majlis, MkaMember.tanzeem).where(MkaMember.id == member_id)
        )
    ).first()
    if row is None or row.user_id is None or row.link_status != "confirmed":
        return None
    user_id = int(row.user_id)
    await _write_profile(db, row, user_id, actor_user_id)  # type: ignore[arg-type]  # reads id/org_id/amc_id/majlis/tanzeem
    return user_id


async def link_member(
    db: AsyncSession, member_id: int, user_id: int, method: str, actor_user_id: Optional[int],
    provisional: bool = False, owner_notice: Optional[str] = None,
) -> bool:
    """Spec "Linking" steps 1-4 in one transaction, step 5 (group sync) after commit.

    Returns ``False`` when nothing was linked: the member is already linked (lost the race), inactive, or the
    user already holds another roster row. A ``False`` leaves the session untouched (the zero-row UPDATE wrote
    nothing; the unique-violation case rolls back only a savepoint), so the caller's loaded objects stay usable.
    On success this COMMITS the session, including any pending work the caller had. If steps 2-4 fail the whole
    transaction is rolled back (member stays unlinked) and the error is re-raised.

    ``provisional=True`` records a temporary link (``link_status='provisional'``, ``provisional_until`` = now + 30
    days) and does NOT supersede the claimant's own pending claim (that claim is the Qaid's confirm item). It does
    not supersede other accounts' pending claims either: each becomes ``contested_provisional`` (security review I2).

    Raises :class:`OfficeAccountError` (nothing written) when ``user_id`` is an office account: membership always sits
    on the personal account."""
    if await is_office_account(db, user_id):
        raise OfficeAccountError(user_id)
    now = utcnow()
    link_status = "provisional" if provisional else "confirmed"
    until = now + timedelta(days=PROVISIONAL_DAYS) if provisional else None
    try:
        async with db.begin_nested():  # savepoint: a unique violation rolls back only this
            result = await db.execute(
                update(MkaMember)
                .where(
                    MkaMember.id == member_id,
                    MkaMember.user_id.is_(None),  # type: ignore[union-attr]
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                )
                .values(
                    user_id=user_id, claimed_at=now, claim_method=method, link_status=link_status,
                    provisional_until=until, updated_at=now, owner_notice=owner_notice if provisional else None,
                )
            )
    except IntegrityError:  # uq_mka_member_org_user: this account already holds another roster row
        return False
    if result.rowcount != 1:
        return False

    try:
        member = (
            await db.execute(select(MkaMember).where(MkaMember.id == member_id).execution_options(populate_existing=True))
        ).scalars().one()
        if not provisional:  # M2: a provisional link writes nothing the account can see (hit == miss)
            await _write_profile(db, member, user_id, actor_user_id)

        pending = (
            await db.execute(
                select(MkaMemberClaim).where(
                    MkaMemberClaim.member_id == member_id,
                    MkaMemberClaim.status == "pending",
                    MkaMemberClaim.user_id != user_id,  # type: ignore[arg-type]
                )
            )
        ).scalars().all()
        proven_claimants = await _proven_users(db, [c.user_id for c in pending]) if provisional else set()
        for claim in pending:
            if provisional:
                # A temporary link must never wipe another account's claim: a claim from an inbox-proven account becomes
                # a contest the Qaid judges (the original reason is kept in the audit trail). An unproven account's
                # claim (``email_unverified``) is left alone: it keeps its normal expiry and blocks nothing.
                if claim.user_id not in proven_claimants:
                    continue
                if claim.reason != CONTESTED_REASON:
                    await audit(
                        db, org_id=member.org_id, actor_user_id=actor_user_id, member_id=member_id, user_id=claim.user_id,
                        action="claim_contested", reason=f"was {claim.reason}",
                    )
                    claim.reason = CONTESTED_REASON
            else:
                claim.status = "superseded"
                claim.decided_at = now
                claim.decided_by = actor_user_id
            db.add(claim)
        await audit(
            db, org_id=member.org_id, actor_user_id=actor_user_id, member_id=member_id, user_id=user_id,
            action="linked", reason=f"{method} (provisional)" if provisional else method,
        )
        org_id = member.org_id
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    logger.info("mka member %s linked to user %s via %s (org %s)", member_id, user_id, method, org_id)
    if not provisional:
        await sync_member_groups_after_save(db, user_id)
    return True


async def unlink_in_transaction(
    db: AsyncSession, member_id: int, actor_user_id: Optional[int], *, keep_history: bool = False,
    only_provisional_holder: Optional[int] = None,
) -> str:
    """The unlink writes of :func:`unlink_member` WITHOUT committing (so a caller can unlink and relink atomically).

    Returns ``"unlinked"`` (the caller commits), ``"none"`` (nothing was linked, nothing written) or ``"lost"``
    (a concurrent unlink won the conditional UPDATE: nothing written, the caller decides what to do).

    ``only_provisional_holder``: unlink ONLY while the member is still PROVISIONALLY linked to this account (a Qaid or
    owner may have confirmed the link since the caller looked); otherwise ``"lost"`` and nothing is written."""
    outcome, _cleared = await _unlink(
        db, member_id, actor_user_id, keep_history=keep_history, only_provisional_holder=only_provisional_holder
    )
    return outcome


async def _unlink(
    db: AsyncSession, member_id: int, actor_user_id: Optional[int], *, keep_history: bool = False,
    only_provisional_holder: Optional[int] = None,
) -> tuple[str, Optional[int]]:
    """:func:`unlink_in_transaction` plus the id of the account the conditional UPDATE actually cleared."""
    member = (
        await db.execute(select(MkaMember).where(MkaMember.id == member_id).execution_options(populate_existing=True))
    ).scalars().first()
    if member is None or member.user_id is None:
        return "none", None
    previous_user, org_id = member.user_id, member.org_id
    if only_provisional_holder is not None and (
        previous_user != only_provisional_holder or member.link_status != "provisional"
    ):
        return "lost", None  # confirmed or re-linked since the caller evaluated it: never unlink a decided link
    guard = [MkaMember.link_status == "provisional"] if only_provisional_holder is not None else []
    result = await db.execute(
        update(MkaMember)
        .where(
            MkaMember.id == member_id,
            *guard,
            MkaMember.user_id == previous_user,  # type: ignore[arg-type]
            # fenced by the link generation too: a replacement link (unlink + admin re-link of the SAME account)
            # must not be removed by a request that read the old one
            MkaMember.claim_epoch == member.claim_epoch,
        )
        .values(
            user_id=None, claimed_at=None, claim_method=None, link_status=None, provisional_until=None,
            owner_notice=None, claim_epoch=MkaMember.claim_epoch + 1, updated_at=utcnow(),
        )
    )
    if result.rowcount != 1:  # someone else unlinked first
        return "lost", None
    reason = None
    profile = (
        await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == previous_user))  # type: ignore[arg-type]
    ).scalars().first()
    if profile is not None and member.amc_id and profile.amc_id == member.amc_id:
        # Otherwise the next import's auto-match would relink the account that was just unlinked.
        profile.amc_id = None
        profile.updated_at = str(datetime.now())
        db.add(profile)
        reason = "amc cleared on unlink"
    await _remember_unlink(db, org_id, member_id, previous_user, None if keep_history else actor_user_id, actor=actor_user_id)
    await audit(
        db, org_id=org_id, actor_user_id=actor_user_id, member_id=member_id, user_id=previous_user,
        action="unlinked", reason=reason,
    )
    return "unlinked", previous_user


async def _remember_unlink(
    db: AsyncSession, org_id: int, member_id: int, user_id: int, actor_user_id: Optional[int], *, actor: Optional[int] = None
) -> None:
    """An unlink must stick (security review I3): record a REJECTED claim for (member, previous holder) so no
    self-claim can re-link them. A claim that is already rejected or superseded keeps its own reason; a pending or
    approved one becomes ``rejected`` / ``unlinked``. An admin re-link (``link_member`` via the admin endpoint) is
    not blocked by this row. No commit."""
    now = utcnow()
    existing = (
        await db.execute(
            select(MkaMemberClaim).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id)
        )
    ).scalars().first()
    if existing is None:
        db.add(
            MkaMemberClaim(
                org_id=org_id, member_id=member_id, user_id=user_id, source="profile_gate", status="rejected",
                reason="unlinked", decided_by=actor, decided_at=now,
            )
        )
        return
    if existing.status in ("rejected", "superseded") and actor_user_id is None:
        return  # an actor-less unlink keeps the existing history
    # An admin / Qaid unlink is a hard block: it overwrites even an ``owner_rejected`` row (round 3).
    existing.status, existing.reason = "rejected", "unlinked"
    existing.decided_by, existing.decided_at = actor, now
    db.add(existing)


async def blocked_claim(db: AsyncSession, member_id: int, user_id: int, *, hard_only: bool = False) -> bool:
    """True when this account was already rejected for this member (a Qaid said no, an owner said "not me", or an
    unlink): self-claims must not link or contest again. ``hard_only`` ignores ``owner_rejected`` rows: the only block
    a later inbox proof (email rule (a)) may override. Qaid rejections and admin unlinks are hard blocks."""
    query = select(MkaMemberClaim.id).where(
        MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id, MkaMemberClaim.status == "rejected"
    )
    if hard_only:
        query = query.where(or_(MkaMemberClaim.reason.is_(None), MkaMemberClaim.reason != "owner_rejected"))  # type: ignore[union-attr]
    return (await db.execute(query)).first() is not None


async def resync_groups(db: AsyncSession, user_id: Optional[int]) -> None:
    """Course/Majlis groups follow the profile; call after a commit that unlinked an account (never raises)."""
    if user_id:
        await sync_member_groups_after_save(db, user_id)


async def unlink_member(db: AsyncSession, member_id: int, actor_user_id: Optional[int]) -> None:
    """Clear the link (and ``link_status`` / ``provisional_until``), bump ``claim_epoch`` (outstanding claim links
    die), clear the profile's roster-written AMC ID and audit, in one transaction (commits)."""
    outcome, cleared = await _unlink(db, member_id, actor_user_id)
    if outcome == "unlinked":
        await db.commit()
        await resync_groups(db, cleared)  # the account the UPDATE really cleared, not one read beforehand
    elif outcome == "lost":
        await db.rollback()
