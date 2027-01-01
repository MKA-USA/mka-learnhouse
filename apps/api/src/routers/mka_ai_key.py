"""MKA fork: the caller's own AI key (mounted at /mka/profile/ai-key, through ``routers/mka_profile``).

Session users only, and only their own key: there is no user id parameter. The key is accepted by PUT and never
returned. The body is parsed by hand so a validation error can't echo it back.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.mka_byok import PROVIDERS, MkaUserAiKey
from src.db.users import APITokenUser, BackofficeAPITokenUser
from src.security.auth import get_authenticated_user
from src.security.impersonation import is_impersonating
from src.services.mka import byok
from src.services.mka.byok import crypto, providers, store
from src.services.mka.member_office import is_office_account
from src.services.security.rate_limiting import check_rate_limit

router = APIRouter()
logger = logging.getLogger(__name__)

PUT_LIMIT, PUT_WINDOW_SECONDS = 5, 600
VERIFY_MESSAGES = {
    "invalid_key": "The provider rejected this key.",
    "invalid_model": "The provider rejected this model name.",
    "quota_exceeded": "The provider says this key is over its quota or out of credit.",
    "provider_error": "The provider could not be reached. Try again.",
}


def _uid(current_user) -> int:
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):
        raise HTTPException(status_code=403, detail="A user session is required")
    uid = getattr(current_user, "id", None)
    if not uid:
        raise HTTPException(status_code=403, detail="A user session is required")
    return uid


def _writer(current_user) -> int:
    uid = _uid(current_user)
    if is_impersonating():
        raise HTTPException(status_code=403, detail="Not available while impersonating")
    return uid


async def _status(db: AsyncSession, user_id: int, row: Optional[MkaUserAiKey]) -> dict:
    return {
        "enabled": byok.is_enabled(),
        "has_key": row is not None,
        "provider": row.provider if row else None,
        "model": row.model if row else None,
        "last4": row.key_last4 if row else None,
        "last_verified_at": f"{row.last_verified_at.isoformat()}Z" if row and row.last_verified_at else None,
        "last_error": row.last_error if row else None,
        "is_office_account": await is_office_account(db, user_id),
    }


@router.get("")
async def api_get_ai_key(
    response: Response,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    uid = _uid(current_user)
    response.headers["Cache-Control"] = "private, no-store"
    return await _status(db_session, uid, await store.get_key(db_session, uid))


def _parse(body: Any) -> tuple[str, str, Optional[str]]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Send provider and key")
    provider, key, model = body.get("provider"), body.get("key"), body.get("model")
    if provider not in PROVIDERS:
        raise HTTPException(status_code=422, detail="Choose a provider: " + ", ".join(PROVIDERS))
    key = key.strip() if isinstance(key, str) else ""
    if not (8 <= len(key) <= 512) or not key.isascii() or not key.isprintable() or " " in key:
        raise HTTPException(status_code=422, detail="That does not look like an API key")
    if model is not None and not isinstance(model, str):
        raise HTTPException(status_code=422, detail="Model must be text")
    model = (model or "").strip() or None
    if model and (len(model) > 200 or not model.isprintable() or " " in model or key in model):
        raise HTTPException(status_code=422, detail="That does not look like a model name")
    return provider, key, model


@router.put("")
async def api_put_ai_key(
    request: Request,
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Check the key with one minimal provider call, then store it encrypted."""
    uid = _writer(current_user)
    if not crypto.is_configured():
        raise HTTPException(status_code=503, detail="AI keys are not configured on this server")
    try:
        allowed, _count, retry_after = check_rate_limit(f"mka_ai_key:{uid}", PUT_LIMIT, PUT_WINDOW_SECONDS)
    except Exception as exc:  # noqa: BLE001 - fail closed without a traceback
        logger.warning("MKA BYOK: rate limit unavailable (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Try again later") from None
    if not allowed:
        raise HTTPException(
            status_code=429, detail="Too many attempts. Try again later.", headers={"Retry-After": str(retry_after)}
        )
    try:
        body = await request.json()
    except ValueError:
        body = None
    provider, key, model = _parse(body)
    await db_session.commit()  # hand the connection back for the provider call
    error = await providers.verify_key(
        provider, key, model or providers.DEFAULT_MODELS[provider]["standard"]
    )
    if error:
        raise HTTPException(status_code=422, detail=VERIFY_MESSAGES[error])
    row = await store.save_key(db_session, uid, provider=provider, api_key=key, model=model)
    return await _status(db_session, uid, row)


@router.delete("")
async def api_delete_ai_key(
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    uid = _writer(current_user)
    await store.delete_key(db_session, uid)
    return await _status(db_session, uid, None)
