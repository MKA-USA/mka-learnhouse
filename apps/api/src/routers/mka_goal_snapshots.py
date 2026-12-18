"""MKA fork: seam C cron endpoint for nightly goal snapshot aggregation, mounted under /mka/automation.

``POST /goal-snapshots/run`` is called daily by the external scheduler with ``X-MKA-Cron-Secret``. It writes
aggregate snapshot rows for every org that has at least one ``MkaMemberCourse`` row, for today (UTC).
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import distinct
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMemberCourse
from src.services.mka.automation_auth import require_cron_secret
from src.services.mka.goals_snapshots import write_snapshots

router = APIRouter()


@router.post("/goal-snapshots/run", dependencies=[Depends(require_cron_secret)])
async def api_run_goal_snapshots(
    response: Response,
    dry_run: bool = Query(True, description="Preview only (default). Nothing is written."),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    today = datetime.now(UTC).date()

    # Find every org that has at least one MkaMemberCourse row
    org_rows = (
        await db_session.execute(
            select(distinct(MkaMemberCourse.org_id))  # type: ignore[arg-type]
        )
    ).all()
    org_ids = [r[0] for r in org_rows]

    total_programs = 0
    total_rows = 0
    for org_id in org_ids:
        result = await write_snapshots(db_session, org_id, today, dry_run=dry_run)
        total_programs += result["programs"]
        total_rows += result["rows"]

    return {
        "orgs": len(org_ids),
        "programs": total_programs,
        "rows": total_rows,
        "dry_run": dry_run,
    }
