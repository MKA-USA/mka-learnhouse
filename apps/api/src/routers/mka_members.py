"""MKA fork: /mka/members (member roster).

* ``POST /import``: org ADMIN session OR org API token with Full Access (org-update) rights, same resolver and
  token rights as ``/mka/compliance/expected/import``. Dry-run by default; ``apply=true`` writes. Org members and
  weaker tokens get 403. Sessions pass ``org_id`` or ``org_slug``; tokens pass ``org_slug``.
"""

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db import mka_member as _mka_member  # noqa: F401  (registers the roster tables with SQLModel metadata at startup)
from src.routers.mka_attributes import _resolve_admin
from src.security.auth import get_authenticated_user
from src.services.mka import members_import as imp
from src.services.mka.token_rights import TOKEN_WRITE_FULL

router = APIRouter()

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
