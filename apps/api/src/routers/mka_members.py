"""MKA fork: /mka/members (member roster).

* ``POST /import``: org ADMIN session OR org API token with Full Access (org-update) rights, same resolver and
  token rights as ``/mka/compliance/expected/import``. Dry-run by default; ``apply=true`` writes. Org members and
  weaker tokens get 403. Sessions pass ``org_id`` or ``org_slug``; tokens pass ``org_slug``.
* ``POST /{member_id}/claim-link``: mint a claim link. Org admin / superadmin or a Qaid whose majlis/region scope
  covers the member (maintainers, department Mohtamims, members and tokens get 403, as does an unknown member).
* ``POST /claim/redeem``: any signed-in account. ALWAYS answers ``{"status": "submitted"}`` whatever the outcome.
"""

from typing import Optional

import logging

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db import mka_member as _mka_member  # noqa: F401  (registers the roster tables with SQLModel metadata at startup)
from src.db.mka_member import MkaMember
from src.db.organizations import Organization
from src.db.users import User
from src.routers.mka_attributes import _resolve_admin
from src.security.auth import get_authenticated_user
from src.services.email.utils import get_org_signup_base_url
from src.services.mka import member_claim_token as claim_token
from src.services.mka import members_import as imp
from src.services.mka.compliance_scope import resolve_scope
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
