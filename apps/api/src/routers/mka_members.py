"""MKA fork: /mka/members (member roster).

* ``POST /import``: org ADMIN session OR org API token with Full Access (org-update) rights, same resolver and
  token rights as ``/mka/compliance/expected/import``. Dry-run by default; ``apply=true`` writes. Org members and
  weaker tokens get 403. Sessions pass ``org_id`` or ``org_slug``; tokens pass ``org_slug``.
* ``POST /{member_id}/claim-link``: mint a claim link. Org admin / superadmin or a Qaid whose majlis/region scope
  covers the member (maintainers, department Mohtamims, members and tokens get 403, as does an unknown member).
* ``POST /claim/redeem``: any signed-in account. ALWAYS answers ``{"status": "submitted"}`` whatever the outcome.
* ``GET ""`` (``org_slug``, ``state``), ``POST /claims/{id}/approve|reject``: the Qaid queue. Scope is
  ``scope_manages_member`` (admins, superadmins, majlis/region Qaideen); everybody else gets 403.
* ``POST /{member_id}/link`` and ``/unlink``: org ADMIN (role 1) or superadmin only, never maintainers or Qaideen.
* ``GET /report`` (``org_slug``, ``course_uuid``): member-wide course report. Scope is ``resolve_scope`` exactly as for the
  compliance reports (membership, MFA, token rights). Every viewer gets rollups, a per-lesson breakdown and ``rows``;
  identity per row shrinks as the scope widens (majlis: full + email; region: first name + last initial + AMC ID;
  all / department: first name + AMC ID). Department Mohtamims only get their department's courses. Maintainers are
  NOT excluded here (reports are not member management).
* ``GET /report/courses``: the member-wide courses the viewer may report on (same scope rules).
* ``GET`` / ``PUT /courses`` (``org_slug``): the member-wide course list; org ADMIN (role 1) or superadmin, no API tokens.
"""

from typing import Optional

import logging

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db import mka_member as _mka_member  # noqa: F401  (registers the roster tables with SQLModel metadata at startup)
from src.db.courses.courses import Course
from src.db.mka_member import MkaMember, MkaMemberClaim, MkaMemberCourse, utcnow
from src.db.organizations import Organization
from src.db.users import User
from src.routers.mka_attributes import _resolve_admin, _target_user
from src.security.auth import get_authenticated_user
from src.services.email.utils import get_org_signup_base_url
from src.services.mka import member_claim_token as claim_token
from src.services.mka import member_queue as queue
from src.services.mka import member_reports as reports
from src.services.mka import members_import as imp
from src.services.mka.member_link import audit, link_member, unlink_member
from src.services.mka.compliance_scope import resolve_scope, uuid_candidates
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
    scope = await resolve_scope(request, current_user, member.org_id, None, db_session)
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


@router.post("/claim/redeem")
async def api_redeem_claim_link(
    body: RedeemIn,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    user_id = getattr(current_user, "id", None)
    if user_id and claim_token.rate_state(int(user_id), mka_client_ip(request)) == "ok":
        try:
            user = await db_session.get(User, int(user_id))
            if user is not None:
                await claim_token.redeem(db_session, body.token, user, request)
        except Exception:  # noqa: BLE001 - the caller sees the same neutral answer whatever happens
            logger.exception("MKA claim link redeem failed for user %s (ignored)", user_id)
            try:
                await db_session.rollback()
            except Exception:  # noqa: BLE001
                logger.exception("MKA claim link rollback failed")
    return {"status": "submitted"}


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
    return await queue.list_members(db_session, scope, state, user_id)


class RejectIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


async def _claim_in_scope(
    claim_id: int, request: Request, current_user, db_session: AsyncSession
) -> tuple[MkaMemberClaim, MkaMember, int]:
    """The claim, its member and the caller's id. 403 for an unknown claim, no session or a member outside the
    caller's scope (same answer for all three)."""
    user_id = getattr(current_user, "id", None)
    claim = await db_session.get(MkaMemberClaim, claim_id) if user_id else None
    member = await db_session.get(MkaMember, claim.member_id) if claim is not None else None
    if claim is None or member is None:
        raise HTTPException(status_code=403, detail="Not allowed")
    scope = await resolve_scope(request, current_user, member.org_id, None, db_session)
    if not await claim_token.scope_manages_member(db_session, scope, member):
        raise HTTPException(status_code=403, detail="Not allowed")
    return claim, member, int(user_id)


async def _require_open(db_session: AsyncSession, claim: MkaMemberClaim) -> None:
    """409 unless the claim is pending and younger than 60 days (a stale one is flipped to ``expired`` first)."""
    if claim.status == "pending" and queue.is_expired(claim):
        await queue.expire_stale(db_session, claim.org_id)
        raise HTTPException(status_code=409, detail="This claim has expired")
    if claim.status != "pending":
        raise HTTPException(status_code=409, detail="This claim is no longer pending")


async def _decide(db_session: AsyncSession, claim_id: int, status: str, actor: Optional[int]) -> bool:
    """Conditional write: only a claim that is STILL pending changes. True when this call made the transition
    (callers audit only then). Does not commit."""
    result = await db_session.execute(
        update(MkaMemberClaim)
        .where(MkaMemberClaim.id == claim_id, MkaMemberClaim.status == "pending")  # type: ignore[arg-type]
        .values(status=status, decided_by=actor, decided_at=utcnow())
    )
    return result.rowcount == 1


@router.post("/claims/{claim_id:int}/approve")
async def api_approve_claim(
    claim_id: int,
    request: Request,
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    claim, member, actor = await _claim_in_scope(claim_id, request, current_user, db_session)
    await _require_open(db_session, claim)
    org_id, member_id, claimant = member.org_id, int(member.id), claim.user_id  # type: ignore[arg-type]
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

    # Already linked to THIS claimant (an earlier approval, an admin link): the claim is simply approved.
    if member.user_id == claimant:
        return await finish_approved()

    # Stage the approval in a savepoint BEFORE linking, so it commits atomically with the link (link_member commits
    # the session's pending work). A claim that is no longer pending (a concurrent reject) must never link.
    staged = await db_session.begin_nested()
    if not await _decide(db_session, claim_id, "approved", actor):
        await staged.rollback()
        raise HTTPException(status_code=409, detail="This claim is no longer pending")
    await audit(db_session, **approved_audit)
    if await link_member(db_session, member_id, claimant, "qaid_approved", actor):
        return {"status": "approved"}
    await staged.rollback()  # link_member wrote nothing; this discards only the staged approval

    current = (
        await db_session.execute(
            select(MkaMember.user_id).where(MkaMember.id == member_id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if current == claimant:  # a concurrent approval linked this very claimant a moment ago
        return await finish_approved()
    if await _decide(db_session, claim_id, "superseded", actor):
        await audit(
            db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant, action="claim_superseded"
        )
    await db_session.commit()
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
    claim, member, actor = await _claim_in_scope(claim_id, request, current_user, db_session)
    await _require_open(db_session, claim)
    org_id, member_id, claimant = member.org_id, member.id, claim.user_id
    if not await _decide(db_session, claim_id, "rejected", actor):
        await db_session.rollback()
        raise HTTPException(status_code=409, detail="This claim is no longer pending")
    await audit(
        db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=claimant,
        action="claim_rejected", reason=(body.reason if body and body.reason else None),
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
    admin = await _resolve_admin(current_user, member.org_id, None, db_session)  # org ADMIN / superadmin only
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
    # Stage the target's own pending claim as approved inside a savepoint, so it commits WITH the link (link_member
    # commits the session's pending work). If the link fails, link_member wrote nothing, so rolling back the savepoint
    # discards exactly the staged write and nothing else.
    staged = await db_session.begin_nested()
    if await _decide(db_session, await _pending_claim_id(db_session, member_id, uid), "approved", actor):
        await audit(db_session, org_id=org_id, actor_user_id=actor, member_id=member_id, user_id=uid, action="claim_approved", reason="admin link")
    if not await link_member(db_session, member_id, uid, "admin", actor):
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
    return await reports.member_report(db_session, scope, course)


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
    await db_session.execute(delete(MkaMemberCourse).where(MkaMemberCourse.org_id == admin.org_id))  # type: ignore[arg-type]
    for course_id, department in wanted.items():
        db_session.add(MkaMemberCourse(org_id=admin.org_id, course_id=course_id, department=department))
    await audit(
        db_session, org_id=admin.org_id, actor_user_id=admin.actor_user_id, member_id=None, user_id=None,
        action="member_courses_set", reason=f"{len(wanted)} courses",
    )
    await db_session.commit()
    return await _member_courses(db_session, admin.org_id)
