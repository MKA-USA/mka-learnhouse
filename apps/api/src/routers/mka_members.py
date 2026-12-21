"""MKA fork: /mka/members (member roster).

* ``POST /import``: org ADMIN session OR org API token with Full Access (org-update) rights, same resolver and
  token rights as ``/mka/compliance/expected/import``. Dry-run by default; ``apply=true`` writes. Org members and
  weaker tokens get 403. Sessions pass ``org_id`` or ``org_slug``; tokens pass ``org_slug``.
* ``POST /{member_id}/claim-link``: mint a claim link. Org admin / superadmin or a Qaid whose majlis/region scope
  covers the member (maintainers, department Mohtamims, members and tokens get 403, as does an unknown member).
* The roster-email owner's confirm / reject endpoints are public (the token proves the inbox) and live in
  ``mka_ownership.py``, mounted without this router's authentication dependency.
* ``POST /claim/redeem``: any signed-in account (API tokens get 403). ALWAYS answers ``{"status": "submitted"}`` whatever the outcome.
* ``GET ""`` (``org_slug``, ``state``), ``POST /claims/{id}/approve|reject``: the Qaid queue. Scope is
  ``scope_manages_member`` (admins, superadmins, majlis/region Qaideen); everybody else gets 403. Row identity follows
  the report tiers (``member_identity``); unclaimed / pending rows of a MAJLIS Qaid also carry the roster ``email``
  (nobody else). API tokens get 403. Approve/reject lock the member row first (a deadlock answers 409); approve
  needs the claimant in the member's org. A ``provisional_link`` claim (a self-claim linked the member provisionally):
  approve confirms the link, reject unlinks. A ``contested_provisional`` approval swaps the provisional holder out.
* ``POST /{member_id}/link`` and ``/unlink``: org ADMIN (role 1) or superadmin only, never maintainers or Qaideen.
* ``GET /report`` (``org_slug``, ``course_uuid``): member-wide course report. Scope is ``resolve_scope`` exactly as for the
  compliance reports (membership, MFA, token rights). Every human viewer gets rollups, a per-lesson breakdown and ``rows``; an org API
  token with read rights (own org) gets the rollups and lessons only: no ``rows`` and no audit row (no identity served);
  identity per row shrinks as the scope widens (majlis: full + email; region: first name + last initial + AMC ID;
  all / department: first name + AMC ID). Department Mohtamims only get their department's courses. Maintainers are
  NOT excluded here (reports are not member management).
* ``GET /report/courses``: the member-wide courses the viewer may report on (same scope rules).
* ``GET`` / ``PUT /courses`` (``org_slug``): the member-wide course list; org ADMIN (role 1) or superadmin, no API tokens.
"""

from datetime import date
from typing import Any, Optional

import logging

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.exc import DBAPIError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db import mka_member as _mka_member  # noqa: F401  (registers the roster tables with SQLModel metadata at startup)
from src.db.courses.courses import Course
from src.db.mka_member import MkaMember, MkaMemberClaim, MkaMemberCourse
from src.db.organizations import Organization
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.routers.mka_attributes import _resolve_admin, _target_user
from src.db.users import APITokenUser, BackofficeAPITokenUser
from src.security.auth import get_authenticated_user
from src.services.email.utils import get_org_signup_base_url
from src.services.mka import member_claim_token as claim_token
from src.services.mka import member_queue as queue
from src.services.mka import member_reports as reports
from src.services.mka import member_view_audit as view_audit
from src.services.mka import members_import as imp
from src.services.mka.member_link import audit, link_member, resync_groups, unlink_in_transaction, unlink_member
from src.services.mka.member_office import (
    OFFICE_ACCOUNT_CONFLICT,
    OFFICE_ACCOUNT_REASON,
    OfficeAccountError,
    is_office_account,
)
from src.services.mka.compliance_scope import resolve_scope, uuid_candidates
from src.services.mka.member_identity import rollups_only
from src.services.mka.goals_programs import ensure_default_programs
from src.services.security.mka_signup_guard import mka_client_ip
from src.services.mka.token_rights import TOKEN_WRITE_FULL

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_IMPORT_BYTES = 10 * 1024 * 1024


@router.post("/import")
async def api_import_members(
    response: Response,
    file: UploadFile = File(..., description="Salesforce report export (CSV)"),
    apply: bool = Query(False, description="false (default) = dry-run: report only, no member rows written"),
    partial: bool = Query(False, description="true = delta file: members absent from it stay active"),
    org_id: Optional[int] = Query(None, description="Session admins: the org"),
    org_slug: Optional[str] = Query(None, description="Org slug (required for API tokens)"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    admin = await _resolve_admin(
        current_user, org_id, org_slug, db_session, allow_token=True, token_right=TOKEN_WRITE_FULL
    )
    data = await file.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="File too large (10 MB max)")
    try:
        parsed = imp.parse_salesforce_csv(data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    report = await imp.run_import(
        db_session, admin.org_id, parsed, apply=apply, partial=partial, actor_user_id=admin.actor_user_id
    )
    return report.to_dict()


class RedeemIn(BaseModel):
    token: str = Field(..., max_length=2048)


def _not_allowed() -> HTTPException:
    """THE answer for an id-addressed handler that refuses: identical for an unknown id, an id in another org and an
    id outside the caller's scope, so the status and body never reveal which ids exist (cross-tenant oracle)."""
    return HTTPException(status_code=403, detail="Not allowed")


async def _id_scope(request: Request, current_user, org_id: int, db_session: AsyncSession):
    """``resolve_scope`` for an org taken from a row the caller named by id: any 403 (e.g. "Not a member of this
    organization" for a foreign org) is flattened into :func:`_not_allowed`."""
    try:
        return await resolve_scope(request, current_user, org_id, None, db_session)
    except HTTPException as exc:
        if exc.status_code in (401, 403, 404, 422):  # every refusal reads the same (API-token 422 included)
            raise _not_allowed() from None
        raise


async def _id_admin(current_user, org_id: int, db_session: AsyncSession):
    """``_resolve_admin`` for an org taken from a row named by id; 403s are flattened like :func:`_id_scope`."""
    try:
        return await _resolve_admin(current_user, org_id, None, db_session)
    except HTTPException as exc:
        if exc.status_code in (401, 403, 404, 422):  # every refusal reads the same (API-token 422 included)
            raise _not_allowed() from None
        raise


@router.post("/{member_id:int}/claim-link")
async def api_mint_claim_link(
    member_id: int,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """The link is built on the org's own public base URL (``get_org_signup_base_url``: verified custom domain,
    else ``{slug}.{domain}``, else the request host), the same helper invitation and verification emails use."""
    response.headers["Cache-Control"] = "private, no-store"
    user_id = getattr(current_user, "id", None)
    member = await db_session.get(MkaMember, member_id) if user_id else None
    if member is None:  # unknown member and no session read the same as "not yours"
        raise HTTPException(status_code=403, detail="Not allowed")
    scope = await _id_scope(request, current_user, member.org_id, db_session)
    if not await claim_token.scope_manages_member(db_session, scope, member):
        raise HTTPException(status_code=403, detail="Not allowed")
    if member.user_id is not None or not member.active:
        raise HTTPException(status_code=409, detail="This member cannot be claimed")
    if not claim_token.claim_secret_configured():
        raise HTTPException(status_code=503, detail="Claim links are not configured")
    org = await db_session.get(Organization, member.org_id)
    token, expires_at = await claim_token.mint_token(db_session, member, int(user_id))
    base = await get_org_signup_base_url(org.slug, request, db_session=db_session, org_id=org.id)  # type: ignore[union-attr]
    return {"url": f"{base.rstrip('/')}/mka/claim?token={token}", "expires_at": expires_at.isoformat()}


@router.post("/{member_id:int}/claim-link/revoke")
async def api_revoke_claim_links(
    member_id: int,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Kill every unredeemed claim link of a member (a link sent to the wrong person). Same authority as minting: an
    admin or the Qaid whose scope covers the member; every refusal reads the same. Audited."""
    response.headers["Cache-Control"] = "private, no-store"
    user_id = getattr(current_user, "id", None)
    member = await db_session.get(MkaMember, member_id) if user_id else None
    if member is None:
        raise HTTPException(status_code=403, detail="Not allowed")
    scope = await _id_scope(request, current_user, member.org_id, db_session)
    if not await claim_token.scope_manages_member(db_session, scope, member):
        raise HTTPException(status_code=403, detail="Not allowed")
    return {"revoked": await claim_token.revoke_tokens(db_session, member, int(user_id))}


@router.post("/claim/redeem")
async def api_redeem_claim_link(
    body: RedeemIn,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):  # a token id is not a user id
        raise HTTPException(status_code=403, detail="A user session is required")
    user_id = getattr(current_user, "id", None)
    office = False
    if user_id and claim_token.rate_state(int(user_id), mka_client_ip(request)) == "ok":
        try:
            user = await db_session.get(User, int(user_id))
            if user is not None:
                # An office account never holds a membership: ``redeem`` refuses it WITHOUT using up the token, and the
                # answer is the same whatever the token (no oracle on the roster).
                office = await is_office_account(db_session, int(user_id))
                await claim_token.redeem(db_session, body.token, user, request)
        except Exception:  # noqa: BLE001 - the caller sees the same neutral answer whatever happens
            logger.exception("MKA claim link redeem failed for user %s (ignored)", user_id)
            try:
                await db_session.rollback()
            except Exception:  # noqa: BLE001
                logger.exception("MKA claim link rollback failed")
    return {"status": OFFICE_ACCOUNT_REASON if office else "submitted"}


# --- Qaid queue ---------------------------------------------------------------------------------------------------


@router.get("")
async def api_list_members(
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    state: str = Query("unclaimed", description="unclaimed | pending | linked | all"),
    user_id: Optional[int] = Query(None, description="With state=linked: only the member linked to this account"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    response.headers["Cache-Control"] = "private, no-store"
    if state not in queue.STATES:
        raise HTTPException(status_code=422, detail="state must be one of: " + ", ".join(queue.STATES))
    scope = await resolve_scope(request, current_user, None, org_slug, db_session)
    if not await queue.can_manage_any(db_session, scope):
        raise HTTPException(status_code=403, detail="Not allowed")
    if (state == "linked" or user_id is not None) and scope.kind == "filtered":  # linked rows: admin scopes only
        raise HTTPException(status_code=403, detail="Not allowed")
    rows = await queue.list_members(db_session, scope, state, user_id)
    await view_audit.record_view(
        db_session, scope, action="view_queue", row_count=len(rows),
        filters=f"state={state}" + (";linked_user_filter" if user_id is not None else ""),
    )
    return rows


class RejectIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


async def _claim_in_scope(
    claim_id: int, request: Request, current_user, db_session: AsyncSession
) -> tuple[MkaMemberClaim, MkaMember, int, Any]:
    """The claim, its member, the caller's id and the caller's scope. 403 for an unknown claim, no session or a member outside the
    caller's scope (same answer for all three)."""
    user_id = getattr(current_user, "id", None)
    claim = await db_session.get(MkaMemberClaim, claim_id) if user_id else None
    member = await db_session.get(MkaMember, claim.member_id) if claim is not None else None
    if claim is None or member is None:
        raise HTTPException(status_code=403, detail="Not allowed")
    scope = await _id_scope(request, current_user, member.org_id, db_session)
    if not await claim_token.scope_manages_member(db_session, scope, member):
        raise HTTPException(status_code=403, detail="Not allowed")
    return claim, member, int(user_id), scope


async def _require_open(db_session: AsyncSession, claim: MkaMemberClaim) -> None:
    """409 unless the claim is pending and still open (a stale one is flipped to ``expired`` first; a provisional
    link claim never ages out)."""
    if claim.status == "pending" and queue.is_expired(claim):
        await queue.expire_stale(db_session, claim.org_id)
        raise HTTPException(status_code=409, detail="This claim has expired")
    if claim.status != "pending":
        raise HTTPException(status_code=409, detail="This claim is no longer pending")


_decide = queue.decide_claim  # conditional write: only a claim that is STILL pending changes (does not commit)

_LOCK_CONFLICT_SQLSTATES = {"40P01", "40001"}  # Postgres: deadlock_detected, serialization_failure


def _is_lock_conflict(exc: DBAPIError) -> bool:
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None) or getattr(getattr(orig, "__cause__", None), "sqlstate", None)
    return code in _LOCK_CONFLICT_SQLSTATES


async def _decision(db_session: AsyncSession, work):
    """Run one Qaid decision. A deadlock or serialization failure (two decisions racing on one member) is a 409, not a
    500: nothing was written and the Qaid can simply retry."""
    try:
        return await work
    except DBAPIError as exc:
        if not _is_lock_conflict(exc):
            raise
        await db_session.rollback()
        raise HTTPException(status_code=409, detail="Another decision on this member is in progress; try again")


async def _lock_member(db_session: AsyncSession, claim: MkaMemberClaim, member_id: int, scope: Any) -> MkaMember:
    """Lock the member row FIRST (every decision takes member then claim, so two decisions on one member queue up
    instead of deadlocking), then reload the member and claim as they are now. The caller's scope is checked again
    against the LOCKED row (a roster import may have moved the member to another majlis, or purged it, since
    ``_claim_in_scope`` ran): the same uniform 403 as for any out-of-scope id."""
    member = (
        await db_session.execute(
            select(MkaMember).where(MkaMember.id == member_id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalars().one_or_none()
    if member is None or not await claim_token.scope_manages_member(db_session, scope, member):
        await db_session.rollback()
        raise _not_allowed()
    await db_session.refresh(claim)
    return member


async def _claimant_in_org(db_session: AsyncSession, claimant: int, org_id: int) -> bool:
    return (
        await db_session.execute(
            select(UserOrganization.user_id).where(UserOrganization.user_id == claimant, UserOrganization.org_id == org_id)
        )
    ).first() is not None


async def _supersede(db_session: AsyncSession, claim_id: int, *, org_id: int, member_id: int, claimant: int, actor: int, reason: str) -> None:
    """Close a claim that can no longer be approved (conditional, audited only on transition) and commit."""
    if await _decide(db_session, claim_id, "superseded", actor):
        await audit(
            db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant,
            action="claim_superseded", reason=reason,
        )
    await db_session.commit()


async def _refuse_office_claimant(db_session: AsyncSession, claimant: int) -> None:
    """409 when the account is an office account (membership sits on the personal account). Releases the locks."""
    if await is_office_account(db_session, claimant):
        await db_session.rollback()
        raise HTTPException(status_code=409, detail=OFFICE_ACCOUNT_CONFLICT)


async def _link_or_409(db_session: AsyncSession, member_id: int, user_id: int, method: str, actor: int) -> bool:
    """``link_member`` with the office-account refusal mapped to 409 (defense in depth behind the explicit checks)."""
    try:
        return await link_member(db_session, member_id, user_id, method, actor)
    except OfficeAccountError:
        await db_session.rollback()
        raise HTTPException(status_code=409, detail=OFFICE_ACCOUNT_CONFLICT) from None


@router.post("/claims/{claim_id:int}/approve")
async def api_approve_claim(
    claim_id: int,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    claim, member, actor, scope = await _claim_in_scope(claim_id, request, current_user, db_session)
    return await _decision(db_session, _approve(db_session, claim, int(member.id), actor, scope))  # type: ignore[arg-type]


async def _approve(db_session: AsyncSession, claim: MkaMemberClaim, member_id: int, actor: int, scope: Any) -> dict:
    claim_id = int(claim.id)  # type: ignore[arg-type]
    member = await _lock_member(db_session, claim, member_id, scope)
    await _require_open(db_session, claim)
    org_id, claimant = member.org_id, claim.user_id  # type: ignore[arg-type]
    await _refuse_office_claimant(db_session, claimant)
    approved_audit = dict(org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant, action="claim_approved")

    async def finish_approved() -> dict:
        """Approve a claim whose member is (now) linked to its claimant: conditional, audited only on transition."""
        if await _decide(db_session, claim_id, "approved", actor):
            await audit(db_session, **approved_audit)
        await db_session.commit()
        status = (await db_session.execute(select(MkaMemberClaim.status).where(MkaMemberClaim.id == claim_id))).scalar_one()
        if status != "approved":  # someone else decided it first (e.g. rejected)
            raise HTTPException(status_code=409, detail="This claim is no longer pending")
        return {"status": "approved"}

    # A provisional link: the Qaid confirms it (hard link). A claim whose link is gone or belongs to somebody else is stale.
    if claim.reason == queue.PROVISIONAL:
        if member.user_id == claimant and member.link_status == "provisional":
            if not await _claimant_in_org(db_session, claimant, org_id):  # security review M7: no hard link outside the org
                await db_session.rollback()
                raise HTTPException(status_code=409, detail="That account is not a member of this organization")
            if await queue.has_contest(db_session, member_id):  # security review I1: decide the dispute first
                await db_session.rollback()
                raise HTTPException(status_code=409, detail="Another account also claims this member; decide that claim first")
            if await queue.confirm_provisional(
                db_session, claim_id=claim_id, member_id=member_id, org_id=org_id, claimant=claimant, actor=actor
            ):
                return {"status": "approved"}
            raise HTTPException(status_code=409, detail="This claim is no longer pending")
        if member.user_id != claimant:
            await _supersede(
                db_session, claim_id, org_id=org_id, member_id=member_id, claimant=claimant, actor=actor,
                reason="provisional link no longer held",
            )
            raise HTTPException(status_code=409, detail="This member is no longer linked to that account")
        return await finish_approved()  # already confirmed (admin link, auto-confirm race)

    # Already linked to THIS claimant (an earlier approval, an admin link): the claim is simply approved.
    if member.user_id == claimant:
        return await finish_approved()

    # Every path below LINKS the claimant: the claimant must belong to the member's org.
    if not await _claimant_in_org(db_session, claimant, org_id):
        await _supersede(
            db_session, claim_id, org_id=org_id, member_id=member_id, claimant=claimant, actor=actor,
            reason="claimant is not a member of the org",
        )
        raise HTTPException(status_code=409, detail="That account is not a member of this organization")

    if claim.reason == queue.CONTESTED:
        return await _approve_contested(db_session, claim_id, member, claimant, actor)

    # Stage the approval in a savepoint BEFORE linking, so it commits atomically with the link (link_member commits
    # the session's pending work). A claim that is no longer pending (a concurrent reject) must never link.
    staged = await db_session.begin_nested()
    if not await _decide(db_session, claim_id, "approved", actor):
        await staged.rollback()
        raise HTTPException(status_code=409, detail="This claim is no longer pending")
    await audit(db_session, **approved_audit)
    if await _link_or_409(db_session, member_id, claimant, "qaid_approved", actor):
        return {"status": "approved"}
    await staged.rollback()  # link_member wrote nothing; this discards only the staged approval

    current = (
        await db_session.execute(
            select(MkaMember.user_id).where(MkaMember.id == member_id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if current == claimant:  # a concurrent approval linked this very claimant a moment ago
        return await finish_approved()
    await _supersede(
        db_session, claim_id, org_id=org_id, member_id=member_id, claimant=claimant, actor=actor, reason=None  # type: ignore[arg-type]
    )
    raise HTTPException(status_code=409, detail="This member could not be linked")


async def _approve_contested(
    db_session: AsyncSession, claim_id: int, member: MkaMember, claimant: int, actor: int
) -> dict:
    """The claimant matched a member who is only PROVISIONALLY linked to somebody else, and the Qaid picks the
    claimant: unlink the holder, link the claimant (confirmed) in ONE transaction, supersede the holder's own
    ``provisional_link`` claim and audit both. 409 if the member was confirmed in the meantime. A member that was
    unlinked meanwhile is simply linked."""
    member_id, org_id, holder = int(member.id), member.org_id, member.user_id  # type: ignore[arg-type]
    if holder is not None and member.link_status != "provisional":
        await _supersede(
            db_session, claim_id, org_id=org_id, member_id=member_id, claimant=claimant, actor=actor,
            reason="member already confirmed",
        )
        raise HTTPException(status_code=409, detail="This member's link was already confirmed")
    staged = await db_session.begin_nested()
    if not await _decide(db_session, claim_id, "approved", actor):
        await staged.rollback()
        raise HTTPException(status_code=409, detail="This claim is no longer pending")
    await audit(
        db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant,
        action="claim_approved", reason="replaces provisional holder" if holder is not None else None,
    )
    if holder is not None:
        holder_claim = await _pending_claim_id(db_session, member_id, holder)
        if await _decide(db_session, holder_claim, "superseded", actor):
            await audit(
                db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=holder,
                action="claim_superseded", reason="provisional link replaced by a Qaid decision",
            )
        # the replaced holder keeps their "superseded" claim: a swap is not a ruling against them (no hard block)
        if await unlink_in_transaction(db_session, member_id, actor, keep_history=True) == "lost":
            await staged.rollback()
            raise HTTPException(status_code=409, detail="This member's link changed; try again")
    if await _link_or_409(db_session, member_id, claimant, "qaid_approved", actor):  # commits the whole swap
        await resync_groups(db_session, holder)  # the displaced holder loses the member's course groups
        return {"status": "approved"}
    await staged.rollback()  # the unlink and approval are discarded together: the holder keeps the member
    await _supersede(
        db_session, claim_id, org_id=org_id, member_id=member_id, claimant=claimant, actor=actor, reason="could not be linked"
    )
    raise HTTPException(status_code=409, detail="This member could not be linked")


@router.post("/claims/{claim_id:int}/reject")
async def api_reject_claim(
    claim_id: int,
    request: Request,
    response: Response,
    body: Optional[RejectIn] = None,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    claim, member, actor, scope = await _claim_in_scope(claim_id, request, current_user, db_session)
    return await _decision(
        db_session, _reject(db_session, claim, int(member.id), actor, body.reason if body and body.reason else None, scope)  # type: ignore[arg-type]
    )


async def _reject(
    db_session: AsyncSession, claim: MkaMemberClaim, member_id: int, actor: int, reason: Optional[str], scope: Any
) -> dict:
    claim_id = int(claim.id)  # type: ignore[arg-type]
    member = await _lock_member(db_session, claim, member_id, scope)
    await _require_open(db_session, claim)
    org_id, claimant = member.org_id, claim.user_id

    if claim.reason == queue.PROVISIONAL and member.user_id == claimant and member.link_status == "provisional":
        # Rejecting a provisional link takes it back: the account is detached from the roster row (its own course
        # progress stays on the account), the profile AMC is cleared and claim_epoch bumped (unlink_member's work).
        staged = await db_session.begin_nested()
        if not await _decide(db_session, claim_id, "rejected", actor):
            await staged.rollback()
            raise HTTPException(status_code=409, detail="This claim is no longer pending")
        await audit(
            db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant,
            action="provisional_rejected", reason=reason,
        )
        if await unlink_in_transaction(db_session, member_id, actor) == "lost":
            await staged.rollback()
            raise HTTPException(status_code=409, detail="This member's link changed; try again")
        await db_session.commit()
        await resync_groups(db_session, claimant)  # the rejected account loses the member's course groups
        return {"status": "rejected"}

    if not await _decide(db_session, claim_id, "rejected", actor):
        await db_session.rollback()
        raise HTTPException(status_code=409, detail="This claim is no longer pending")
    await audit(
        db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant,
        action="claim_rejected", reason=reason,
    )
    await db_session.commit()
    return {"status": "rejected"}


# --- admin link / unlink ------------------------------------------------------------------------------------------


class LinkIn(BaseModel):
    user_id: int


async def _admin_member(member_id: int, current_user, db_session: AsyncSession):
    user_id = getattr(current_user, "id", None)
    member = await db_session.get(MkaMember, member_id) if user_id else None
    if member is None:  # unknown member and no session read the same as "not yours"
        raise HTTPException(status_code=403, detail="Not allowed")
    admin = await _id_admin(current_user, member.org_id, db_session)  # org ADMIN / superadmin only
    return admin, member


async def _pending_claim_id(db_session: AsyncSession, member_id: int, user_id: int) -> int:
    """Id of the (member, user) claim if it is pending, else 0 (matches nothing in :func:`_decide`)."""
    found = (
        await db_session.execute(
            select(MkaMemberClaim.id).where(
                MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id,
                MkaMemberClaim.status == "pending",
            )
        )
    ).scalar_one_or_none()
    return int(found or 0)


@router.post("/{member_id:int}/link")
async def api_admin_link(
    member_id: int,
    body: LinkIn,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    admin, member = await _admin_member(member_id, current_user, db_session)
    user = await _target_user(admin, body.user_id, db_session)  # 404 unless the account is in the member's org
    uid, actor = int(user.id), admin.actor_user_id  # type: ignore[arg-type]
    org_id = member.org_id
    await _refuse_office_claimant(db_session, uid)
    # Stage the target's own pending claim as approved inside a savepoint, so it commits WITH the link (link_member
    # commits the session's pending work). If the link fails, link_member wrote nothing, so rolling back the savepoint
    # discards exactly the staged write and nothing else.
    staged = await db_session.begin_nested()
    if await _decide(db_session, await _pending_claim_id(db_session, member_id, uid), "approved", actor):
        await audit(db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=uid, action="claim_approved", reason="admin link")
    if not await _link_or_409(db_session, member_id, uid, "admin", actor):
        await staged.rollback()
        raise HTTPException(status_code=409, detail="This member cannot be linked to that account")
    return {"status": "linked"}


@router.post("/{member_id:int}/unlink")
async def api_admin_unlink(
    member_id: int,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    admin, member = await _admin_member(member_id, current_user, db_session)
    if member.user_id is None:
        raise HTTPException(status_code=409, detail="This member is not linked")
    await unlink_member(db_session, member_id, int(admin.actor_user_id))  # type: ignore[arg-type]
    return {"status": "unlinked"}


# --- member-wide course reports -----------------------------------------------------------------------------------


@router.get("/report")
async def api_member_report(
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    course_uuid: str = Query(..., max_length=200, description="A member-wide course"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    scope = await resolve_scope(request, current_user, None, org_slug, db_session)
    _link, course = await reports.resolve_report_course(db_session, scope, course_uuid)  # 403 / 404
    if not rollups_only(scope):  # a token read must not write: only human viewers trigger the auto-confirm
        await queue.confirm_stale_provisional_safely(db_session, scope.org_id)  # a link past its 30 days is confirmed before counting (a lock conflict skips it)
    await db_session.refresh(course)  # a skipped auto-confirm rolled the session back, which expires the loaded course
    result = await reports.member_report(db_session, scope, course)
    course_uuid_served = str(result["course"]["course_uuid"])
    if not rollups_only(scope):  # a token rollup serves no identity data, so there is nothing to audit
        await view_audit.record_view(
            db_session, scope, action="view_report", row_count=len(result.get("rows", [])), filters=f"course={course_uuid_served}"
        )
    return result


@router.get("/report/courses")
async def api_report_courses(
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    """The member-wide courses the viewer can open a report for (same scope rules as ``/report``)."""
    response.headers["Cache-Control"] = "private, no-store"
    scope = await resolve_scope(request, current_user, None, org_slug, db_session)
    return await reports.viewer_courses(db_session, scope)


class MemberCourseIn(BaseModel):
    course_uuid: str = Field(..., max_length=200)
    department: Optional[str] = Field(None, max_length=100)


async def _member_courses(db_session: AsyncSession, org_id: int) -> list[dict]:
    rows = (
        await db_session.execute(
            select(MkaMemberCourse, Course)
            .join(Course, Course.id == MkaMemberCourse.course_id)
            .where(MkaMemberCourse.org_id == org_id, Course.org_id == org_id)
            .order_by(Course.name, MkaMemberCourse.id)  # type: ignore[arg-type]
        )
    ).all()
    return [{"course_uuid": c.course_uuid, "name": c.name, "department": link.department} for link, c in rows]


@router.get("/courses")
async def api_list_member_courses(
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    response.headers["Cache-Control"] = "private, no-store"
    admin = await _resolve_admin(current_user, None, org_slug, db_session)
    return await _member_courses(db_session, admin.org_id)


@router.put("/courses")
async def api_set_member_courses(
    body: list[MemberCourseIn],
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    """Replace the whole list. Every course must belong to the org (404 otherwise, nothing is written)."""
    response.headers["Cache-Control"] = "private, no-store"
    admin = await _resolve_admin(current_user, None, org_slug, db_session)
    wanted: dict[int, Optional[str]] = {}
    for item in body:
        course = (
            await db_session.execute(
                select(Course).where(Course.org_id == admin.org_id, Course.course_uuid.in_(uuid_candidates(item.course_uuid)))  # type: ignore[attr-defined]
            )
        ).scalars().first()
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        if course.id in wanted:
            raise HTTPException(status_code=422, detail="A course can be listed only once")
        wanted[int(course.id)] = (item.department or "").strip() or None  # type: ignore[arg-type]
    # Serialise replacements per org: two admins saving at once would both delete an empty list and then both insert
    await db_session.execute(select(Organization.id).where(Organization.id == admin.org_id).with_for_update())  # type: ignore[arg-type]
    await db_session.execute(delete(MkaMemberCourse).where(MkaMemberCourse.org_id == admin.org_id))  # type: ignore[arg-type]
    for course_id, department in wanted.items():
        db_session.add(MkaMemberCourse(org_id=admin.org_id, course_id=course_id, department=department))
    await audit(
        db_session, org_id=admin.org_id, actor_user_id=admin.actor_user_id, member_id=None, user_id=None,
        action="member_courses_set", reason=f"{len(wanted)} courses",
    )
    await db_session.commit()
    try:  # a new member-wide course with a department gets its default goals program (the list above is already saved)
        await ensure_default_programs(db_session, admin.org_id, date.today())
    except Exception:  # noqa: BLE001 - the nightly snapshot job retries; the saved list must still answer
        logger.exception("MKA default goals programs failed for org %s (ignored)", admin.org_id)
        await db_session.rollback()
    return await _member_courses(db_session, admin.org_id)
