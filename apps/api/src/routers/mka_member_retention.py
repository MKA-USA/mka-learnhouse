"""MKA fork: seam C cron endpoint for the roster audit retention, mounted under /mka/automation by ``mka_automation.py``.

``POST /member-retention/run`` is called daily by the external scheduler with ``X-MKA-Cron-Secret`` (the only gate).
It deletes roster audit / import / view-audit rows past the retention window (3 years by default). Counts only."""

from fastapi import APIRouter, Depends, Query, Response
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.services.mka import member_retention
from src.services.mka.automation_auth import require_cron_secret

router = APIRouter()


@router.post("/member-retention/run", dependencies=[Depends(require_cron_secret)])
async def api_run_member_retention(
    response: Response,
    dry_run: bool = Query(True, description="Count only (default). Deleting needs dry_run=false."),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    return await member_retention.purge_expired(db_session, dry_run=dry_run)
