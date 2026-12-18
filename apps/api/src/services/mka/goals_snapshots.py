"""MKA fork: nightly aggregate snapshot writer and reader for department goals.

Writes one ``MkaGoalSnapshot`` row per (program, date, region, majlis) by calling the metrics engine's ``reconstruct``
for today's cutoff. Reads back snapshot rows and rebuilds ``Cell`` objects, falling back to "reconstructed" for
milestones that did not exist when the snapshot was taken.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import and_, delete, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_goals import MkaGoalProgram, MkaGoalSnapshot
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_calendar import cutoff, term_of
from src.services.mka.goals_metrics import Cell, reconstruct
from src.services.mka.goals_programs import can_read, ensure_default_programs


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def write_snapshots(
    db: AsyncSession, org_id: int, day: date, *, dry_run: bool, with_scores: bool = True
) -> dict:
    """Reconstruct the cells at ``day``'s cutoff for every program of this org/term and persist them as snapshot rows.

    Scores are current-only values, so they are stored only when ``with_scores`` (the nightly run for yesterday). A
    backfill of an earlier day passes ``with_scores=False``: it stores zero scores and ``scores_recorded=False``, and
    readers show the scores for that date as "not recorded".

    Idempotent: deletes existing rows for (program_id, snapshot_date) before inserting. ``dry_run`` counts but writes
    nothing (including skipping ``ensure_default_programs``).
    A ``with_scores=False`` run skips (and counts in ``skipped``) any program whose day already has recorded scores.
    """
    if not dry_run:
        await ensure_default_programs(db, org_id, day)
    programs = (
        await db.execute(
            select(MkaGoalProgram).where(MkaGoalProgram.org_id == org_id, MkaGoalProgram.term == term_of(day))
        )
    ).scalars().all()
    program_count = len(programs)

    scope = Scope("all", org_id, "cron")
    day_str = day.isoformat()
    c = cutoff(day)
    total_rows = 0
    skipped = 0

    for program in programs:
        if not with_scores:
            # A backfill has no scores to offer: never replace a snapshot that already recorded them.
            recorded = (
                await db.execute(
                    select(MkaGoalSnapshot.id).where(
                        MkaGoalSnapshot.program_id == program.id,
                        MkaGoalSnapshot.snapshot_date == day_str,
                        MkaGoalSnapshot.scores_recorded.is_(True),  # type: ignore[attr-defined]
                    ).limit(1)
                )
            ).first()
            if recorded is not None:
                skipped += 1
                continue
        data = await reconstruct(db, scope, program, [c], with_scores=with_scores)
        cells = data[c]

        if not dry_run:
            await db.execute(
                delete(MkaGoalSnapshot).where(
                    MkaGoalSnapshot.program_id == program.id,
                    MkaGoalSnapshot.snapshot_date == day_str,
                )
            )

        for cell in cells:
            # Valid milestones only (reconstruct seeds them with 0); invalid ones stay absent so M1 reports None.
            ms_json = {str(mid): cnt for mid, cnt in cell.milestones.items()}
            passed_json = {str(aid): cnt for aid, cnt in cell.passed.items()} if with_scores else {}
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
                scored_count=cell.scored_count if with_scores else 0,
                score_sum=cell.score_sum if with_scores else 0.0,
                passed=passed_json,
                scores_recorded=with_scores,
                created_at=_now(),
            )
            if not dry_run:
                db.add(row)
            total_rows += 1

        if not dry_run:
            await db.commit()

    return {"programs": program_count, "rows": total_rows, "skipped": skipped, "dry_run": dry_run}


def _scope_rows(scope: Scope, rows: list[MkaGoalSnapshot]) -> list[MkaGoalSnapshot]:
    """Row scoping mirrors member_reports._scope_clauses: ``filtered`` + region/majlis keeps matching rows; a department
    filter keeps all rows; an unknown field or an empty value fails closed (no rows)."""
    if scope.kind == "filtered" and scope.filter_field != "department":
        wanted = (scope.filter_value or "").strip().casefold()
        if scope.filter_field in ("region", "majlis") and wanted:
            col = scope.filter_field
            return [r for r in rows if (getattr(r, col) or "").strip().casefold() == wanted]
        return []
    return rows


def _row_cell(r: MkaGoalSnapshot) -> Cell:
    return Cell(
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
        milestones={int(k): v for k, v in (r.milestones or {}).items()},
        scored_count=r.scored_count,
        score_sum=r.score_sum,
        passed={int(k): v for k, v in (r.passed or {}).items()},
    )


async def latest_cells(
    db: AsyncSession, scope: Scope, programs: list[MkaGoalProgram]
) -> dict[int, tuple[str, list[Cell]]]:
    """Each readable program's LATEST snapshot as ``{program_id: (snapshot_date, scoped cells)}``, in ONE query.

    Programs without a snapshot are absent. Foreign-org or unreadable programs are skipped (fail closed), and the rows
    pass through the same scope filter as :func:`cells_at`.
    """
    ids = [p.id for p in programs if p.id is not None and p.org_id == scope.org_id and can_read(scope, p)]
    if not ids:
        return {}
    latest = (
        select(MkaGoalSnapshot.program_id, func.max(MkaGoalSnapshot.snapshot_date).label("d"))
        .where(MkaGoalSnapshot.org_id == scope.org_id, MkaGoalSnapshot.program_id.in_(ids))  # type: ignore[attr-defined]
        .group_by(MkaGoalSnapshot.program_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(MkaGoalSnapshot).join(
                latest, and_(MkaGoalSnapshot.program_id == latest.c.program_id, MkaGoalSnapshot.snapshot_date == latest.c.d)
            )
        )
    ).scalars().all()
    by_program: dict[int, list[MkaGoalSnapshot]] = {}
    for r in rows:
        by_program.setdefault(r.program_id, []).append(r)
    return {pid: (rs[0].snapshot_date, [_row_cell(r) for r in _scope_rows(scope, rs)]) for pid, rs in by_program.items()}


async def cells_on(
    db: AsyncSession, scope: Scope, programs: list[MkaGoalProgram], day: date
) -> dict[int, tuple[list[Cell], bool]]:
    """Each readable program's snapshot AT ``day`` as ``{program_id: (scoped cells, scores_recorded)}``, in ONE query.

    Programs without a snapshot on that date are absent. Same fail-closed rules and scope filter as
    :func:`latest_cells`.
    """
    ids = [p.id for p in programs if p.id is not None and p.org_id == scope.org_id and can_read(scope, p)]
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(MkaGoalSnapshot).where(
                MkaGoalSnapshot.org_id == scope.org_id,
                MkaGoalSnapshot.program_id.in_(ids),  # type: ignore[attr-defined]
                MkaGoalSnapshot.snapshot_date == day.isoformat(),
            )
        )
    ).scalars().all()
    by_program: dict[int, list[MkaGoalSnapshot]] = {}
    for r in rows:
        by_program.setdefault(r.program_id, []).append(r)
    return {
        pid: ([_row_cell(r) for r in _scope_rows(scope, rs)], all(r.scores_recorded is not False for r in rs))
        for pid, rs in by_program.items()
    }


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
    Scope filtering: ``filtered`` + region/majlis keeps matching rows; a department filter keeps all rows; any other
    field or an empty value yields no rows (fails closed).
    """
    day_str = day.isoformat()
    if scope.org_id != program.org_id or not can_read(scope, program):
        # Fail closed: foreign org, none/own, or a department viewer of another department see no rows.
        return [], {"m2": "snapshot", "m3": "snapshot", "m4": "snapshot", "m5": "snapshot", "m5p": "snapshot",
                    **{f"m1:{mid}": "reconstructed" for mid in milestone_ids}}
    rows = (
        await db.execute(
            select(MkaGoalSnapshot).where(
                MkaGoalSnapshot.org_id == scope.org_id,
                MkaGoalSnapshot.program_id == program.id,
                MkaGoalSnapshot.snapshot_date == day_str,
            )
        )
    ).scalars().all()

    if not rows:
        return None

    cells = [_row_cell(r) for r in _scope_rows(scope, list(rows))]

    # Build source map
    snapshot_ms_ids = set()
    for r in rows:
        snapshot_ms_ids.update(int(k) for k in (r.milestones or {}))

    score_src = "snapshot" if all(r.scores_recorded is not False for r in rows) else "not_recorded"
    sources: dict[str, str] = {
        "m2": "snapshot",
        "m3": "snapshot",
        "m4": "snapshot",
        "m5": score_src,
        "m5p": score_src,
    }
    for mid in milestone_ids:
        key = f"m1:{mid}"
        if mid in snapshot_ms_ids:
            sources[key] = "snapshot"
        else:
            sources[key] = "reconstructed"

    return cells, sources
