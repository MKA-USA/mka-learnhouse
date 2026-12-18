"""MKA fork: seam C cron endpoint for nightly goal snapshot aggregation, mounted under /mka/automation.

``POST /goal-snapshots/run`` is called daily by the external scheduler with ``X-MKA-Cron-Secret``. It writes
aggregate snapshot rows for every org that has at least one ``MkaMemberCourse`` row, for the previous UTC day.

The previous day is used so that ``cutoff(day)`` (today 00:00 UTC) is already in the past and the day is complete.
Scores are current values read at run time, a few hours after that cutoff (accepted, R6). A failing org is rolled
back and logged without stopping the others; any failure makes the response a 500 so the cron step fails loudly.
"""

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import distinct
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMemberCourse
from src.services.mka.automation_auth import require_cron_secret
from src.services.mka.goals_snapshots import write_snapshots

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/goal-snapshots/run", dependencies=[Depends(require_cron_secret)])
async def api_run_goal_snapshots(
    response: Response,
    dry_run: bool = Query(True, description="Preview only (default). Nothing is written."),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    day = datetime.now(UTC).date() - timedelta(days=1)

    # Find every org that has at least one MkaMemberCourse row
    org_rows = (
        await db_session.execute(
            select(distinct(MkaMemberCourse.org_id))  # type: ignore[arg-type]
        )
    ).all()
    org_ids = [r[0] for r in org_rows]

    total_programs = 0
    total_rows = 0
    errors = 0
    for org_id in org_ids:
        try:
            result = await write_snapshots(db_session, org_id, day, dry_run=dry_run)
        except Exception:
            errors += 1
            await db_session.rollback()
            logger.exception("goal snapshot failed for org %s", org_id)
            continue
        total_programs += result["programs"]
        total_rows += result["rows"]

    if errors:
        response.status_code = 500

    return {
        "orgs": len(org_ids),
        "programs": total_programs,
        "rows": total_rows,
        "dry_run": dry_run,
        "errors": errors,
    }
