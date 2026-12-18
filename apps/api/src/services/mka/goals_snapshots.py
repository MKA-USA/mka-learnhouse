"""MKA fork: nightly aggregate snapshot writer and reader for department goals.

Writes one ``MkaGoalSnapshot`` row per (program, date, region, majlis) by calling the metrics engine's ``reconstruct``
for today's cutoff. Reads back snapshot rows and rebuilds ``Cell`` objects, falling back to "reconstructed" for
milestones that did not exist when the snapshot was taken.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_goals import MkaGoalProgram, MkaGoalSnapshot
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_calendar import cutoff, term_of
from src.services.mka.goals_metrics import Cell, reconstruct
from src.services.mka.goals_programs import ensure_default_programs, list_milestones


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def write_snapshots(
    db: AsyncSession, org_id: int, day: date, *, dry_run: bool
) -> dict:
    """Reconstruct today's cells for every program of this org/term and persist them as snapshot rows.

    Idempotent: deletes existing rows for (program_id, snapshot_date) before inserting. ``dry_run`` counts but writes
    nothing (including skipping ``ensure_default_programs``).
    """
    # Count programs that would be created without actually creating them when dry_run.
    if dry_run:
        term = term_of(day)
        programs = (
            await db.execute(
                select(MkaGoalProgram).where(
                    MkaGoalProgram.org_id == org_id, MkaGoalProgram.term == term
                )
            )
        ).scalars().all()
        program_count = len(programs)
    else:
        created = await ensure_default_programs(db, org_id, day)  # noqa: F841
        term = term_of(day)
        programs = (
            await db.execute(
                select(MkaGoalProgram).where(
                    MkaGoalProgram.org_id == org_id, MkaGoalProgram.term == term
                )
            )
        ).scalars().all()
        program_count = len(programs)

    scope = Scope("all", org_id, "cron")
    day_str = day.isoformat()
    c = cutoff(day)
    total_rows = 0

    for program in programs:
        data = await reconstruct(db, scope, program, [c], with_scores=True)
        cells = data[c]
        milestones = await list_milestones(db, program)
        ms_ids = [m.id for m in milestones]

        if not dry_run:
            await db.execute(
                delete(MkaGoalSnapshot).where(
                    MkaGoalSnapshot.program_id == program.id,
                    MkaGoalSnapshot.snapshot_date == day_str,
                )
            )

        for cell in cells:
            ms_json = {str(mid): cell.milestones.get(mid, 0) for mid in ms_ids}
            passed_json = {str(aid): cnt for aid, cnt in cell.passed.items()}
            row = MkaGoalSnapshot(
                org_id=org_id,
                program_id=program.id,
                snapshot_date=day_str,
                region=cell.region,
                majlis=cell.majlis,
                roster=cell.roster,
                claimed=cell.claimed,
                unconfirmed=cell.unconfirmed,
                not_started=cell.not_started,
                in_progress=cell.in_progress,
                completed=cell.completed,
                lessons_done_sum=cell.lessons_done_sum,
                progress_sum=cell.progress_sum,
                lesson_count=cell.lesson_count,
                milestones=ms_json,
                scored_count=cell.scored_count,
                score_sum=cell.score_sum,
                passed=passed_json,
                created_at=_now(),
            )
            if not dry_run:
                db.add(row)
            total_rows += 1

        if not dry_run:
            await db.commit()

    return {"programs": program_count, "rows": total_rows, "dry_run": dry_run}


async def cells_at(
    db: AsyncSession,
    scope: Scope,
    program: MkaGoalProgram,
    day: date,
    milestone_ids: list[int],
    assessment_ids: list[int],
) -> tuple[list[Cell], dict[str, str]] | None:
    """Rebuild Cell objects from snapshot rows for (program, day). None when no rows exist.

    The source map says where each metric came from: ``"snapshot"`` for metrics stored in the snapshot,
    ``"reconstructed"`` for milestone ids that were not present in the snapshot JSON (created after the snapshot).
    Scope filtering: ``kind == "filtered"`` with ``filter_field`` region/majlis keeps only matching rows; a department
    filter keeps all rows (programs are org-wide, the snapshot rows carry region/majlis).
    """
    day_str = day.isoformat()
    rows = (
        await db.execute(
            select(MkaGoalSnapshot).where(
                MkaGoalSnapshot.program_id == program.id,
                MkaGoalSnapshot.snapshot_date == day_str,
            )
        )
    ).scalars().all()

    if not rows:
        return None

    # Apply scope filtering
    filtered_rows = list(rows)
    if scope.kind == "filtered" and scope.filter_field in ("region", "majlis"):
        wanted = (scope.filter_value or "").strip().casefold()
        if not wanted:
            filtered_rows = []
        else:
            col = scope.filter_field
            filtered_rows = [
                r for r in rows
                if (getattr(r, col) or "").strip().casefold() == wanted
            ]

    cells: list[Cell] = []
    for r in filtered_rows:
        ms = {int(k): v for k, v in (r.milestones or {}).items()}
        pa = {int(k): v for k, v in (r.passed or {}).items()}
        cells.append(Cell(
            region=r.region,
            majlis=r.majlis,
            roster=r.roster,
            claimed=r.claimed,
            unconfirmed=r.unconfirmed,
            not_started=r.not_started,
            in_progress=r.in_progress,
            completed=r.completed,
            lessons_done_sum=r.lessons_done_sum,
            progress_sum=r.progress_sum,
            lesson_count=r.lesson_count,
            milestones=ms,
            scored_count=r.scored_count,
            score_sum=r.score_sum,
            passed=pa,
        ))

    # Build source map
    snapshot_ms_ids = set()
    for r in rows:
        snapshot_ms_ids.update(int(k) for k in (r.milestones or {}))

    sources: dict[str, str] = {
        "m2": "snapshot",
        "m3": "snapshot",
        "m4": "snapshot",
        "m5": "snapshot",
        "m5p": "snapshot",
    }
    for mid in milestone_ids:
        key = f"m1:{mid}"
        if mid in snapshot_ms_ids:
            sources[key] = "snapshot"
        else:
            sources[key] = "reconstructed"

    return cells, sources
