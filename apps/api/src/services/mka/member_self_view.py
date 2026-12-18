"""MKA fork: the self-claim answer must not be readable back (security review M2).

``GET /mka/profile/me`` used to show the roster's AMC ID, majlis, region and tanzeem after a provisional link and the
caller's own values after a miss: an enumeration oracle over (AMC ID, last name) pairs. While a claim is IN FLIGHT the
learner-facing profile therefore carries no roster-derived field and one neutral ``claim_status: "pending"``, the same
for a hit, a mismatch, an unknown AMC, an inactive row, a contest and a rate-limited attempt.

In flight = the account has no CONFIRMED link and (a provisional link, or a pending claim, or a claim attempt in the
last ``PROVISIONAL_DAYS`` days). A confirmed link (import match, proven roster email, Qaid, admin) is unchanged. Admin
profile reads (``/mka/profile/user/{id}``) are not touched: admins may see the stored values.
"""

from datetime import timedelta

from sqlalchemy import or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import PROVISIONAL_DAYS, MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.services.users.mka_profile import profile_status

# Audit actions every claim attempt writes for the caller (``member_claim``): all outcomes, hit or miss.
ATTEMPT_ACTIONS = (
    "rate_limited", "rate_limit_unavailable", "claim_refused", "claim_no_org", "already_linked", "unknown_amc",
    "email_unverified", "claim_blocked", "claim_pending", "claim_contested",
)
NEUTRAL_FIELDS = ("amc_id", "majlis", "region", "tanzeem")


async def claim_in_flight(db: AsyncSession, user_id: int) -> bool:
    linked = (await db.execute(select(MkaMember.link_status).where(MkaMember.user_id == user_id))).scalars().all()
    if any(status != "provisional" for status in linked):
        return False  # a confirmed (or admin / import) link shows its roster values as before
    if linked:
        return True  # provisional
    pending = (
        await db.execute(
            select(MkaMemberClaim.id).where(MkaMemberClaim.user_id == user_id, MkaMemberClaim.status == "pending")
        )
    ).first()
    if pending is not None:
        return True
    since = utcnow() - timedelta(days=PROVISIONAL_DAYS)
    attempt = (
        await db.execute(
            select(MkaMemberAudit.id).where(
                or_(MkaMemberAudit.actor_user_id == user_id, MkaMemberAudit.user_id == user_id),
                MkaMemberAudit.user_id == user_id,
                MkaMemberAudit.action.in_(ATTEMPT_ACTIONS),  # type: ignore[attr-defined]
                MkaMemberAudit.created_at >= since,  # type: ignore[arg-type]
            )
        )
    ).first()
    return attempt is not None


async def self_profile_status(db: AsyncSession, user_id: int) -> dict:
    """``profile_status`` for the account itself (``GET /mka/profile/me``), neutral while a claim is in flight. The
    answer to ``PUT /mka/profile/me`` is the profile as it was saved BEFORE the claim ran, so it carries no claim
    outcome and stays as it was."""
    out = await profile_status(db, user_id)
    if out.get("complete") and await claim_in_flight(db, user_id):
        for key in NEUTRAL_FIELDS:
            out[key] = None
        out["claim_status"] = "pending"
    return out
