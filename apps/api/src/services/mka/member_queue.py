"""MKA fork: the Qaid approval queue and the unclaimed list (member roster, Task 6).

Every read and decision here goes through ``member_claim_token.scope_manages_member`` (superadmin, org ADMIN, or a
majlis/region Qaid whose unit matches the member; never maintainers, department Mohtamims or API tokens). A row
outside the caller's scope is never returned.

Pending claims older than ``PENDING_TTL`` (60 days) are ``expired``: :func:`expire_stale` flips them (committing)
whenever the queue is read or a decision is attempted, and every query here also excludes them by age.

``provisional_link`` claims (a self-claim linked the member temporarily) are NEVER expired and never aged out of a
query: :func:`confirm_stale_provisional` auto-confirms the link after 30 days and approves the claim instead. It runs
wherever ``expire_stale`` runs (the queue list, the digest, the report). A ``contested_provisional`` claim does not
expire either while its member is still provisionally linked (a contest is a dispute the Qaid must decide), and an
auto-confirm never happens while any other account has a pending claim on the member.

Identity shown per row follows the viewer's tier (``member_identity``); a claimant's full account name and email are
shown only to the majlis tier and admins.
"""

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import and_, exists, func, or_, update
from sqlalchemy.exc import DBAPIError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberOwnershipToken, utcnow
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.services.mka.compliance_scope import Scope, resolve_scope
from src.services.mka.member_claim_token import scope_manages_member
from src.services.mka.member_identity import full_account_view, tier_identity
from src.services.users.users import inbox_proven
from src.services.mka.member_link import CONTESTED_REASON, PROVISIONAL_REASON, apply_confirmed_values, audit, last_name_matches, resync_groups

logger = logging.getLogger(__name__)

PENDING_TTL = timedelta(days=60)
PROVISIONAL = PROVISIONAL_REASON  # claim reason: the member is linked provisionally to the claimant
CONTESTED = CONTESTED_REASON  # claim reason: the member is provisionally linked to somebody else
CONTEST_ESCALATION = timedelta(days=14)  # a contest older than this is flagged as overdue in the digest
STATES = ("unclaimed", "pending", "linked", "all")


def cutoff(now: Optional[datetime] = None) -> datetime:
    return (now or utcnow()) - PENDING_TTL


def is_expired(claim: MkaMemberClaim, now: Optional[datetime] = None) -> bool:
    """Contests are never expired here: :func:`expire_stale` flips one only once its member is no longer provisional."""
    return claim.reason not in (PROVISIONAL, CONTESTED) and claim.created_at < cutoff(now)


def _open_pending():
    """SQL: a pending claim the Qaid can still act on (young enough, or a provisional link / contest, which never age out)."""
    return or_(
        MkaMemberClaim.created_at >= cutoff(),  # type: ignore[arg-type]
        MkaMemberClaim.reason.in_([PROVISIONAL, CONTESTED]),  # type: ignore[union-attr]
    )


def _member_still_provisional():
    return exists().where(MkaMember.id == MkaMemberClaim.member_id, MkaMember.link_status == "provisional")


def _blocking_claim():
    """SQL (on ``mka_member_claim``): a claim that can hold a decision back: a contest, or a pending claim from an
    inbox-proven account. An unproven account's claim (``email_unverified``) never blocks anything."""
    proven = exists().where(
        User.id == MkaMemberClaim.user_id,
        User.email_verified.is_(True),  # type: ignore[attr-defined]
        or_(User.email_verified_at.is_(None), User.email_verified_at != ""),  # type: ignore[union-attr]
    )
    return or_(MkaMemberClaim.reason == CONTESTED, proven)


def _owner_not_notified():
    """SQL (correlated to ``mka_member``): the roster email's owner must be told about this link and has not been
    (``owner_notice = 'required'``, set with the link, flipped to 'sent' only after delivery). Such a link never
    auto-confirms: the Qaid decides (fail closed). NULL (no notice needed) and 'sent' pass."""
    return func.coalesce(MkaMember.owner_notice, "") == "required"  # IS DISTINCT FROM semantics for NULL


def _owner_can_still_reject(now):
    """SQL (correlated to ``mka_member``): an unused, unexpired ownership token exists for the member's current holder
    and epoch, so the roster email's owner can still say "this wasn't me"."""
    return exists().where(
        MkaMemberOwnershipToken.member_id == MkaMember.id,
        MkaMemberOwnershipToken.user_id == MkaMember.user_id,
        MkaMemberOwnershipToken.claim_epoch == MkaMember.claim_epoch,
        MkaMemberOwnershipToken.used_at.is_(None),
        MkaMemberOwnershipToken.expires_at > now,
    )


def _other_pending_claim():
    """SQL (correlated to ``mka_member``): another account than the member's holder has a blocking pending claim."""
    return exists().where(
        MkaMemberClaim.member_id == MkaMember.id,
        MkaMemberClaim.status == "pending",
        MkaMemberClaim.user_id != MkaMember.user_id,  # type: ignore[arg-type]
        _blocking_claim(),
    )


def _awaiting_decision():
    """SQL: the member a pending claim is about is open to it: unlinked, or only provisionally linked."""
    return or_(MkaMember.user_id.is_(None), MkaMember.link_status == "provisional")  # type: ignore[union-attr]


async def has_contest(db: AsyncSession, member_id: int) -> bool:
    """A blocking pending claim from an account other than the member's current holder (a dispute: the Qaid decides it)."""
    return (
        await db.execute(
            select(MkaMemberClaim.id)
            .join(MkaMember, MkaMember.id == MkaMemberClaim.member_id)
            .where(
                MkaMember.id == member_id,
                MkaMember.user_id.is_not(None),  # type: ignore[union-attr]
                MkaMemberClaim.status == "pending",
                MkaMemberClaim.user_id != MkaMember.user_id,  # type: ignore[arg-type]
                _blocking_claim(),
            )
            .limit(1)
        )
    ).first() is not None


async def decide_claim(db: AsyncSession, claim_id: int, status: str, actor: Optional[int]) -> bool:
    """Conditional write: only a claim that is STILL pending changes. True when this call made the transition
    (callers audit only then). Does not commit."""
    result = await db.execute(
        update(MkaMemberClaim)
        .where(MkaMemberClaim.id == claim_id, MkaMemberClaim.status == "pending")  # type: ignore[arg-type]
        .values(status=status, decided_by=actor, decided_at=utcnow())
    )
    return result.rowcount == 1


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
                or_(
                    MkaMemberClaim.reason.is_(None),
                    MkaMemberClaim.reason.not_in([PROVISIONAL, CONTESTED]),  # type: ignore[union-attr]
                    and_(MkaMemberClaim.reason == CONTESTED, ~_member_still_provisional()),
                ),
            )
            .values(status="expired", decided_at=utcnow())
            .returning(MkaMemberClaim.id, MkaMemberClaim.member_id, MkaMemberClaim.user_id)
        )
    ).all()
    for _id, member_id, user_id in flipped:
        await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="claim_expired")
    await db.commit()
    return len(flipped)


async def confirm_stale_provisional(db: AsyncSession, org_id: int) -> int:
    """Auto-confirm this org's provisional links past ``provisional_until`` and commit. Like :func:`expire_stale`, one
    ``UPDATE ... RETURNING`` decides which rows THIS call flipped, so concurrent readers never double-process. For
    each: the claimant's pending ``provisional_link`` claim becomes ``approved`` (``decided_by`` NULL, reason
    ``auto_confirmed``) and one ``auto_confirmed`` audit row is written. Only a link whose ownership email was actually
    SENT to the roster address (``owner_notice = 'sent'``) is hardened by the clock (security review M2): no roster
    email, a notice still due, or a test-redirected mail wait for the Qaid. A member with a pending claim from another
    account is skipped (and its contests are never superseded here). Returns the number of links confirmed."""
    now = utcnow()
    in_org = exists().where(UserOrganization.user_id == MkaMember.user_id, UserOrganization.org_id == MkaMember.org_id)
    # Security review M7: an account outside the member's org is never hardened by the clock. It stays provisional;
    # the skip is audited once per member.
    outside = (
        await db.execute(
            select(MkaMember.id, MkaMember.user_id).where(
                MkaMember.org_id == org_id, MkaMember.link_status == "provisional",
                MkaMember.user_id.is_not(None), MkaMember.provisional_until < now, ~in_org,  # type: ignore[union-attr,operator]
            )
        )
    ).all()
    for member_id, user_id in outside:
        already = (
            await db.execute(
                select(MkaMemberAudit.id).where(MkaMemberAudit.member_id == member_id, MkaMemberAudit.action == "auto_confirm_skipped")
            )
        ).first()
        if already is None:
            await audit(
                db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
                action="auto_confirm_skipped", reason="account is not a member of the org",
            )
    eligible = [
        MkaMember.org_id == org_id,
        MkaMember.active.is_(True),  # an import-deactivated member keeps its provisional link; the clock never hardens it
        MkaMember.link_status == "provisional",
        MkaMember.user_id.is_not(None),  # type: ignore[union-attr]
        MkaMember.provisional_until < now,  # type: ignore[operator]
        in_org,
        MkaMember.owner_notice == "sent",  # M2: only a link whose owner email actually reached the roster address
        ~_owner_can_still_reject(now),  # a case-(b) link waits until the roster email owner's links expire
        ~_other_pending_claim(),  # a dispute (or any rival claim) is the Qaid's to decide, never the clock's
    ]
    candidates = (await db.execute(select(MkaMember.id, MkaMember.user_id).where(*eligible))).all()
    flipped: list[tuple[int, int]] = []
    holders: list[Optional[int]] = []
    for member_id, user_id in candidates:
        # One savepoint per member: a row that cannot be confirmed (profile write error, ...) is skipped and audited, and
        # every other member of the org still confirms. The conditional UPDATE re-checks the eligibility under the lock.
        staged = await db.begin_nested()
        try:
            result = await db.execute(
                update(MkaMember).where(MkaMember.id == member_id, *eligible)
                .values(link_status="confirmed", provisional_until=None, owner_notice=None, updated_at=now)
            )
            if result.rowcount != 1:
                await staged.rollback()
                continue
            await db.execute(
                update(MkaMemberClaim)
                .where(
                    MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id,
                    MkaMemberClaim.status == "pending", MkaMemberClaim.reason == PROVISIONAL,
                )
                .values(status="approved", decided_by=None, decided_at=now, reason="auto_confirmed")
            )
            await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="auto_confirmed")
            holder = await apply_confirmed_values(db, member_id)  # M2: same commit as the confirmation
            await staged.commit()
        except Exception:  # noqa: BLE001 - one bad row must not stop the others
            await staged.rollback()
            logger.exception("MKA auto-confirm skipped member %s (org %s)", member_id, org_id)
            already = (
                await db.execute(
                    select(MkaMemberAudit.id).where(MkaMemberAudit.member_id == member_id, MkaMemberAudit.action == "auto_confirm_failed")
                )
            ).first()
            if already is None:
                await audit(
                    db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
                    action="auto_confirm_failed", reason="roster values could not be applied; left for the Qaid",
                )
            continue
        flipped.append((member_id, user_id))
        holders.append(holder)
    await db.commit()
    for holder in holders:
        await resync_groups(db, holder)  # best effort, after the commit (never raises)
    return len(flipped)


async def confirm_stale_provisional_safely(db: AsyncSession, org_id: int) -> int:
    """:func:`confirm_stale_provisional` for READ paths (queue list, member report): a deadlock or serialization
    failure against a concurrent Qaid decision skips the auto-confirm for this request (the next read retries it)
    instead of failing the read (security review M4). Other DATABASE errors still propagate; any non-database error is
    logged and skipped (a read path never 500s because of an auto-confirm)."""
    try:
        return await confirm_stale_provisional(db, org_id)
    except DBAPIError as exc:
        orig = getattr(exc, "orig", None)
        code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None) or getattr(getattr(orig, "__cause__", None), "sqlstate", None)
        if code not in {"40P01", "40001"}:
            raise
        logger.info("MKA auto-confirm skipped for org %s: lock conflict with a concurrent decision", org_id)
        await db.rollback()
        return 0
    except Exception:  # noqa: BLE001 - never fail a read because of the clock-driven confirm
        logger.exception("MKA auto-confirm skipped for org %s: unexpected error", org_id)
        await db.rollback()
        return 0


async def confirm_provisional(
    db: AsyncSession, *, claim_id: int, member_id: int, org_id: int, claimant: int, actor: int
) -> bool:
    """A Qaid confirms a provisional link: hard link, claim approved, ``link_confirmed`` audited, in one commit.
    Conditional on the member still being provisionally linked to THIS claimant; False (nothing written) otherwise,
    and always False while a contest is pending (the Qaid decides the dispute first, security review I1)."""
    now = utcnow()
    if await has_contest(db, member_id):
        await db.rollback()
        return False
    result = await db.execute(
        update(MkaMember)
        .where(MkaMember.id == member_id, MkaMember.user_id == claimant, MkaMember.link_status == "provisional")  # type: ignore[arg-type]
        .values(link_status="confirmed", provisional_until=None, owner_notice=None, updated_at=now)
    )
    if result.rowcount != 1 or not await decide_claim(db, claim_id, "approved", actor):
        await db.rollback()
        return False
    await audit(db, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant, action="link_confirmed")
    holder = await apply_confirmed_values(db, member_id, actor)  # M2: the roster values land only now, in the SAME commit
    await db.commit()
    await resync_groups(db, holder)  # best effort, after the commit (never raises)
    return True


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


def _row(
    scope: Scope, member: MkaMember, state: str, claim: Optional[tuple] = None, disputed: bool = False,
    owner_not_notified: bool = False,
) -> dict:
    roster_email = state in ("unclaimed", "pending")  # the majlis Qaid also sees the roster email on these rows
    row = {"id": member.id, **tier_identity(scope, member, include_roster_email=roster_email), "majlis": member.majlis, "region": member.region, "state": state}
    if disputed:  # a provisionally linked member that another account also claims: the Qaid decides the dispute
        row["disputed"] = True
    if owner_not_notified:  # a case-(b) provisional link whose owner email was never sent: only the Qaid can confirm it
        row["owner_not_notified"] = True
    if state == "linked":
        row["link_status"] = member.link_status
    if claim is not None:
        c, user = claim
        first, last = (user.first_name or "").strip(), (user.last_name or "").strip()
        out = {
            "id": c.id, "created_at": c.created_at.isoformat(), "reason": c.reason,
            # live, not stored: an email_unverified / amc_conflict claim can still carry a matching name
            "last_name_matches": last_name_matches(user.last_name or "", member.last_name),
            "auto_confirms_at": (
                member.provisional_until.isoformat()
                if c.reason == PROVISIONAL and member.provisional_until and member.owner_notice == "sent" else None
            ),
        }
        if full_account_view(scope):
            out["account_name"] = f"{first} {last}".strip() or (user.username or "")
            out["account_email"] = user.email
        else:  # regional / national / department: first name + last initial, never an email
            out["account_name"] = f"{first} {last[0]}.".strip() if last else first
        row["claim"] = out
    return row


async def list_members(db: AsyncSession, scope: Scope, state: str, user_id: Optional[int] = None) -> list[dict]:
    """Rows for the queue. A member with several pending claims yields one ``pending`` row per claim (same ``id``,
    different ``claim.id``). Expired claims are flipped first and never listed. ``user_id`` narrows the ``linked``
    rows to one account (the admin profile dialog's "linked member")."""
    await expire_stale(db, scope.org_id)
    await confirm_stale_provisional_safely(db, scope.org_id)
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
                        _awaiting_decision(),
                        MkaMember.active.is_(True),  # type: ignore[attr-defined]
                        MkaMemberClaim.status == "pending",
                        _open_pending(),
                    )
                    .order_by(MkaMemberClaim.created_at, MkaMemberClaim.id)  # type: ignore[arg-type]
                )
            ).all()
        )
    # the holder's own provisional claim and every rival claim on the same member (read before anything can expire rows)
    disputed = {
        m.id for m, c, u in pending_pairs
        if m.user_id is not None and c.user_id != m.user_id and (c.reason == CONTESTED or inbox_proven(u))
    }
    not_notified: set = set()
    if pending_pairs:
        not_notified = set(
            (
                await db.execute(
                    select(MkaMember.id).where(
                        MkaMember.id.in_([m.id for m, _, _ in pending_pairs]),  # type: ignore[attr-defined]
                        MkaMember.link_status == "provisional", _owner_not_notified(),
                    )
                )
            ).scalars().all()
        )
    allowed_pending = set()
    if pending_pairs:
        scoped = await _in_scope(db, scope, [m for m, _, _ in pending_pairs])
        allowed_pending = {m.id for m in scoped}
    has_pending = {m.id for m, _, _ in pending_pairs}  # every pending member, in scope or not (for "unclaimed")

    if state in ("pending", "all"):
        out += [
            _row(scope, m, "pending", (c, u), disputed=m.id in disputed, owner_not_notified=m.id in not_notified)
            for m, c, u in pending_pairs if m.id in allowed_pending
        ]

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
        out += [_row(scope, m, "unclaimed") for m in await _in_scope(db, scope, [m for m in members if m.id not in has_pending])]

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
        out += [_row(scope, m, "linked") for m in await _in_scope(db, scope, list(members))]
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
                    _awaiting_decision(),
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                    MkaMemberClaim.status == "pending",
                    _open_pending(),
                )
            )
        ).scalars().all()
    )


async def overdue_contest_members(db: AsyncSession, org_id: int) -> list[MkaMember]:
    """Members behind a pending contest older than ``CONTEST_ESCALATION`` (one entry per contest): the digest
    escalates these."""
    return list(
        (
            await db.execute(
                select(MkaMember)
                .join(MkaMemberClaim, MkaMemberClaim.member_id == MkaMember.id)
                .where(
                    MkaMember.org_id == org_id,
                    MkaMember.link_status == "provisional",
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                    MkaMemberClaim.status == "pending",
                    MkaMemberClaim.reason == CONTESTED,
                    MkaMemberClaim.created_at < utcnow() - CONTEST_ESCALATION,  # type: ignore[arg-type]
                )
            )
        ).scalars().all()
    )


async def flagged_members(db: AsyncSession, org_id: int) -> list[MkaMember]:
    """Members whose roster-email owner answered "this wasn't me" in the last 30 days and which are unlinked again:
    the digest lists them as "flagged" so a Qaid can follow up."""
    return list(
        (
            await db.execute(
                select(MkaMember)
                .join(MkaMemberClaim, MkaMemberClaim.member_id == MkaMember.id)
                .where(
                    MkaMember.org_id == org_id,
                    MkaMember.user_id.is_(None),  # type: ignore[union-attr]
                    MkaMember.active.is_(True),  # type: ignore[attr-defined]
                    MkaMemberClaim.status == "rejected",
                    MkaMemberClaim.reason == "owner_rejected",
                    MkaMemberClaim.decided_at >= utcnow() - timedelta(days=30),  # type: ignore[operator]
                )
            )
        ).scalars().all()
    )


async def claims_waiting_for(db: AsyncSession, org_id: int, user_id: Optional[int], claim_members: list[MkaMember]) -> int:
    """How many of ``claim_members`` (from :func:`pending_claim_members`) this recipient may decide. Fails closed:
    no account, or any error resolving the scope, counts as 0 (a digest line is never worth failing a send) and the
    session stays usable (the work runs in a savepoint)."""
    if not claim_members or not user_id:
        return 0
    try:
        # A savepoint: a SQL error here rolls back to it and leaves the caller's transaction usable, so the rest of the
        # digest run keeps working (a Postgres transaction that saw an error rejects every later statement).
        async with db.begin_nested():
            scope = await resolve_scope(None, SimpleNamespace(id=user_id), org_id, None, db)  # type: ignore[arg-type]
            if not await can_manage_any(db, scope):
                return 0
            by_id = {m.id: m for m in claim_members}
            allowed = {m.id for m in await _in_scope(db, scope, list(by_id.values()))}
    except Exception:  # noqa: BLE001
        logger.warning("MKA digest: claim count failed for a recipient (counted as 0)", exc_info=True)
        return 0
    return sum(1 for m in claim_members if m.id in allowed)
