"""MKA fork: the PUBLIC roster-email ownership endpoints (mounted at /mka/members/ownership, no auth dependency).

``GET /{confirm|reject}?token=`` only checks that the emailed link is still good (a mail scanner opening it changes
nothing). ``POST /{confirm|reject}`` (token in the JSON body or ``?token=``) does it. The token proves the inbox, so
no login is needed; API-token callers still get 403. An invalid, used, expired or stale token always answers 400.
See ``services/mka/member_ownership.py``.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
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


@router.get("/{action}")
async def api_ownership_check(
    action: str,
    request: Request,
    response: Response,
    token: str = Query("", max_length=2048),
    current_user=Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Is this link still good? Reads only, so a link scanner opening the email changes nothing."""
    _ownership_guard(action, request, response, current_user)
    if not await ownership.check(db_session, token, action):
        raise HTTPException(status_code=400, detail="This link is no longer valid")
    return {"status": "ready", "action": action}


@router.post("/{action}")
async def api_ownership_decide(
    action: str,
    request: Request,
    response: Response,
    body: Optional[OwnershipIn] = None,
    token: str = Query("", max_length=2048),
    current_user=Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _ownership_guard(action, request, response, current_user)
    supplied = (body.token if body and body.token else None) or token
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
