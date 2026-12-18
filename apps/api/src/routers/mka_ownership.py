"""MKA fork: the PUBLIC roster-email ownership endpoints (mounted at /mka/members/ownership, no auth dependency).

``POST /{confirm|reject}/check`` only checks that the emailed link is still good; ``POST /{confirm|reject}`` does it.
The token is always in the JSON body (never in a query string, so it stays out of access logs). A GET changes nothing
and answers 405 (a mail scanner opening the email link only loads the web page). The token proves the inbox, so
no login is needed; API-token callers still get 403. An invalid, used, expired or stale token always answers 400.
See ``services/mka/member_ownership.py``.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.users import APITokenUser, BackofficeAPITokenUser
from src.routers.mka_members import _is_lock_conflict
from src.security.auth import get_current_user
from src.services.mka import member_ownership as ownership
from src.services.security.mka_signup_guard import mka_client_ip

router = APIRouter()


class OwnershipIn(BaseModel):
    token: Optional[str] = Field(None, max_length=2048)


def _ownership_guard(action: str, request: Request, response: Response, current_user) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):
        raise HTTPException(status_code=403, detail="Not allowed")
    if action not in ("confirm", "reject"):
        raise HTTPException(status_code=404, detail="Not found")
    if ownership.ip_limited(mka_client_ip(request)):
        raise HTTPException(status_code=429, detail="Too many attempts; try again later")


@router.post("/{action}/check")
async def api_ownership_check(
    action: str,
    request: Request,
    response: Response,
    body: Optional[OwnershipIn] = None,
    current_user=Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Is this link still good? Reads only. Names the linked account by masked email and first-name initial (M1)."""
    _ownership_guard(action, request, response, current_user)
    account = await ownership.describe(db_session, (body.token if body and body.token else ""), action)
    if account is None:
        raise HTTPException(status_code=400, detail="This link is no longer valid")
    return {"status": "ready", "action": action, "account": account}


@router.post("/{action}")
async def api_ownership_decide(
    action: str,
    request: Request,
    response: Response,
    body: Optional[OwnershipIn] = None,
    current_user=Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _ownership_guard(action, request, response, current_user)
    supplied = body.token if body and body.token else ""
    try:
        outcome = await ownership.redeem(db_session, supplied, action)
    except DBAPIError as exc:
        if not _is_lock_conflict(exc):
            raise
        await db_session.rollback()
        raise HTTPException(status_code=409, detail="Please try again")
    if outcome is None:
        raise HTTPException(status_code=400, detail="This link is no longer valid")
    return {"status": outcome}
