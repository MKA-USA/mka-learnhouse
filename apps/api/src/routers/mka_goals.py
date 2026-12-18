"""MKA fork: /mka/goals (department goals, spec sections 5, 7 and 8).

Aggregates only: no endpoint here returns a member row, name, AMC id, email or user id (drill-down goes to
``/mka/members/report``, which enforces the identity tiers). Scope is ``resolve_scope`` exactly as for the member report.

* A department head reads and writes their own department's programs; region and majlis viewers read every program
  restricted to their rows and never write; admins and national read and write; API tokens read only; ``own`` and
  ``none`` get nothing. Every id-addressed refusal (unknown, foreign, forbidden) is the same ``403 Not allowed``,
  and ``can_read`` runs BEFORE any snapshot or reconstruct read (no existence oracle, no wasted work).
* Reads of one program (report, series, csv) are audited as ``view_goals`` and fail open for every tier.
* ``GET /departments`` never creates programs and never reconstructs: its headline is the program's latest snapshot.
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db import mka_goals as _mka_goals  # noqa: F401  (registers the goal tables with SQLModel metadata at startup)
from src.db.courses.assignments import Assignment
from src.db.courses.courses import Course
from src.db.mka_goals import MkaGoalMilestone, MkaGoalProgram, MkaGoalProgramCourse, MkaGoalTarget
from src.routers.mka_attributes import _resolve_admin
from src.security.auth import get_authenticated_user
from src.services.mka import goals_programs as programs
from src.services.mka import goals_targets as targets
from src.services.mka import attributes as attrs
from src.services.mka.compliance import dept_name
from src.services.mka.identity_sync import EXCLUDED_DEPARTMENTS
from src.services.mka import member_view_audit as view_audit
from src.services.mka.compliance_scope import Scope, require_national_roster, resolve_scope
from src.services.mka.goals_calendar import cutoff, parse_term, quarter_ends, quarter_of, term_bounds, term_of
from src.services.mka.goals_metrics import MAX_CUTOFFS, Cell, group, reconstruct, summarize
from src.services.mka.goals_snapshots import cells_at, cells_on, latest_cells

router = APIRouter()
logger = logging.getLogger(__name__)

HISTORY_CAVEAT = (
    "History is reconstructed from lesson completion dates, not from a daily record, so it can differ slightly "
    "from what was true on that day (for example, members who joined the roster later are counted in earlier dates)."
)
SCORES_CAVEAT = "Scores are recorded only for today, so they are not available for earlier dates without a snapshot."
GroupBy = Literal["national", "region", "majlis"]


def _today() -> date:
    """The server's clock, assumed UTC (spec section 5). Patched in tests."""
    return date.today()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


# --- program context -----------------------------------------------------------------------------------------------


@dataclass
class Ctx:
    """Everything a read needs about a program, loaded once and shared with ``reconstruct``."""

    course_ids: list[int]
    lessons: list[dict]
    milestones: list[MkaGoalMilestone]
    valid: dict[int, bool]
    assessments: list[dict]

    @property
    def milestone_ids(self) -> list[int]:
        return [m.id for m in self.milestones]  # type: ignore[misc]

    @property
    def assessment_ids(self) -> list[int]:
        return [a["id"] for a in self.assessments]


async def _ctx(db: AsyncSession, program: MkaGoalProgram) -> Ctx:
    course_ids = await programs.program_course_ids(db, program)
    lessons = await programs.program_lessons(db, program, course_ids)
    milestones = await programs.list_milestones(db, program)
    valid = {m.id: programs.milestone_prefix(lessons, m) is not None for m in milestones}  # type: ignore[misc]
    assessments: list[dict] = []
    if course_ids:
        rows = await db.execute(
            select(Assignment.id, Assignment.title, Assignment.pass_threshold_percentage)
            .where(Assignment.course_id.in_(course_ids), Assignment.ungraded.is_not(True))  # type: ignore[attr-defined]
            .order_by(Assignment.id)  # type: ignore[arg-type]
        )
        assessments = [
            {"id": i, "name": title, "pass_threshold": t if t is not None else 50} for i, title, t in rows.all()
        ]
    return Ctx(course_ids, lessons, milestones, valid, assessments)


# --- helpers -------------------------------------------------------------------------------------------------------


async def _scope(request: Request, current_user, org_slug: str, db: AsyncSession) -> Scope:
    scope = await resolve_scope(request, current_user, None, org_slug, db)
    require_national_roster(scope)  # org maintainers / custom update roles are outside the national tier (M5)
    return scope


async def _can_manage_member_courses(current_user, org_slug: str, db: AsyncSession) -> bool:
    """Read-only mirror of the guard on ``PUT /mka/members/courses``: the same ``_resolve_admin`` call, refusal read as False."""
    try:
        await _resolve_admin(current_user, None, org_slug, db)
    except HTTPException:
        return False
    return True


async def _program(db: AsyncSession, scope: Scope, program_uuid: str) -> MkaGoalProgram:
    """403 ``Not allowed`` for an unknown uuid, another org's program or one the viewer may not read."""
    return await programs.get_program(db, scope, program_uuid)


def _program_dict(p: MkaGoalProgram) -> dict:
    return {
        "program_uuid": p.program_uuid, "department": p.department, "term": p.term, "name": p.name,
        "objective": p.objective, "auto": p.auto,
    }


def _clean(summary: dict) -> dict:
    """JSON-ready summary: milestone and assessment ids become string keys."""
    out = dict(summary)
    out["m1"] = {str(k): v for k, v in summary["m1"].items()}
    out["m5p"] = {str(k): v for k, v in summary["m5p"].items()}
    return out


def _actual(summary: dict, target: MkaGoalTarget) -> Optional[float]:
    metric = target.metric
    if metric == "M1":
        return summary["m1"].get(target.milestone_id)
    if metric == "M5p":
        return summary["m5p"].get(target.assignment_id)
    value = summary.get(metric.lower())
    return float(value) if value is not None else None


def _target_status(
    program: MkaGoalProgram, rows: list[MkaGoalTarget], summary: Optional[dict], eval_day: date, real_today: date
) -> list[dict]:
    """Targets judged for the figures of ``eval_day`` (``summary``; None = no figures, so ``no_data``). A quarter's
    verdict is closed (on_track / behind) once ``eval_day`` reaches its end and that end day has passed (R19)."""
    term_start = term_bounds(program.term)[0]
    ends = quarter_ends(program.term)
    out = []
    for t in rows:
        qe = ends[t.quarter - 1]
        st = targets.status(
            t.target_value, _actual(summary, t) if summary is not None else None, quarter_end=qe, today=eval_day,
            term_start=term_start, closed=targets.is_closed(eval_day, qe, real_today),
        )
        out.append({"quarter": t.quarter, "metric": t.metric, "milestone_id": t.milestone_id, "assignment_id": t.assignment_id, **st})
    return out


def _finalize(summary: dict, sources: dict[str, str]) -> dict:
    """Scores that were not recorded for the date read as ``None``, never as a misleading 0."""
    if sources.get("m5") == "not_recorded":
        summary["m5"] = None
        summary["m5_coverage"] = {"scored": 0, "roster": summary["roster"]}
    if sources.get("m5p") == "not_recorded":
        summary["m5p"] = {k: None for k in summary["m5p"]}
    return summary


def _merge_late(cells: list[Cell], fresh: list[Cell], late_ids: list[int]) -> None:
    """Copy milestones created after a snapshot from a fresh reconstruction into the snapshot's cells."""
    by_key = {(x.region, x.majlis): x for x in fresh}
    for cell in cells:
        src = by_key.get((cell.region, cell.majlis))
        if src is None:
            continue
        for mid in late_ids:
            if mid in src.milestones:
                cell.milestones[mid] = src.milestones[mid]


async def _load_day(
    db: AsyncSession, scope: Scope, program: MkaGoalProgram, ctx: Ctx, day: date, today: date
) -> tuple[list[Cell], dict[str, str]]:
    """Cells for one date: the snapshot when there is one (milestones created since are reconstructed), else a
    reconstruction at the day's cutoff. Scores are reconstructed only for today."""
    snap = await cells_at(db, scope, program, day, ctx.milestone_ids, ctx.assessment_ids)
    if snap is not None:
        cells, sources = snap
        late = [mid for mid in ctx.milestone_ids if sources.get(f"m1:{mid}") == "reconstructed"]
        if late:
            c = cutoff(day)
            _merge_late(cells, (await _reconstruct(db, scope, program, ctx, [c], False))[c], late)
        return cells, sources
    scored = day == today
    c = cutoff(day)
    cells = (await _reconstruct(db, scope, program, ctx, [c], scored))[c]
    sources = _recon_sources(ctx, scored)
    return cells, sources


async def _reconstruct(db: AsyncSession, scope: Scope, program: MkaGoalProgram, ctx: Ctx, cutoffs: list[str], scored: bool):
    return await reconstruct(
        db, scope, program, cutoffs, with_scores=scored,
        course_ids=ctx.course_ids, lessons=ctx.lessons, milestones=ctx.milestones,
    )


def _recon_sources(ctx: Ctx, scored: bool) -> dict[str, str]:
    score_src = "reconstructed" if scored else "not_recorded"
    return {
        "m2": "reconstructed", "m3": "reconstructed", "m4": "reconstructed", "m5": score_src, "m5p": score_src,
        **{f"m1:{mid}": "reconstructed" for mid in ctx.milestone_ids},
    }


def _caveats(sources: dict[str, str]) -> list[str]:
    out = []
    if any(v == "reconstructed" for v in sources.values()):
        out.append(HISTORY_CAVEAT)
    if any(v == "not_recorded" for v in sources.values()):
        out.append(SCORES_CAVEAT)
    return out


async def _audit(db: AsyncSession, scope: Scope, program: MkaGoalProgram, rows: int, **filters: Any) -> None:
    detail = "&".join([f"program={program.program_uuid}", *(f"{k}={v}" for k, v in filters.items())])
    await view_audit.record_view(db, scope, action="view_goals", row_count=rows, filters=detail)


def _as_of(as_of: Optional[date], today: date) -> date:
    day = as_of or today
    if day > today:
        raise HTTPException(status_code=422, detail="as_of must not be in the future")
    return day


# --- departments ---------------------------------------------------------------------------------------------------


@router.get("/departments")
async def api_departments(
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    term: Optional[str] = Query(None, max_length=20, description="e.g. 2026-27; defaults to the current term"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    """Departments the viewer can see with each program's headline (latest snapshot, no reconstruct) and, for the
    term's most recently closed quarter, its verdict read from the snapshot at that quarter's end date."""
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    if scope.kind not in ("all", "filtered"):  # own / none read nothing, like every other goals route
        raise HTTPException(status_code=403, detail="Not allowed")
    today = _today()
    try:
        wanted_term = parse_term(term) if term else term_of(today)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid term") from None
    plist = await programs.list_programs(db_session, scope, None, wanted_term)
    ends = quarter_ends(wanted_term)
    closed_quarters = [i + 1 for i, d in enumerate(ends) if d < today]
    last_q: Optional[int] = closed_quarters[-1] if closed_quarters else None
    cur_q: Optional[int] = quarter_of(today)[1] if wanted_term == term_of(today) else None
    quarters = {q for q in (cur_q, last_q) if q is not None}
    latest = await latest_cells(db_session, scope, plist) if plist else {}
    last_cells = await cells_on(db_session, scope, plist, ends[last_q - 1]) if plist and last_q else {}
    target_rows: dict[int, list[MkaGoalTarget]] = {}
    target_rows_all = (
        (
            await db_session.execute(
                select(MkaGoalTarget)
                .where(MkaGoalTarget.program_id.in_([p.id for p in plist]), MkaGoalTarget.quarter.in_(quarters))  # type: ignore[attr-defined]
                .order_by(MkaGoalTarget.metric, MkaGoalTarget.id)  # type: ignore[arg-type]
            )
        ).scalars().all()
        if plist and quarters
        else []
    )
    for t in target_rows_all:
        target_rows.setdefault(t.program_id, []).append(t)

    program_courses: dict[int, list[dict]] = {}
    if plist:
        for pid, uuid, name in (
            await db_session.execute(
                select(MkaGoalProgramCourse.program_id, Course.course_uuid, Course.name)
                .join(Course, Course.id == MkaGoalProgramCourse.course_id)  # type: ignore[arg-type]
                .where(MkaGoalProgramCourse.program_id.in_([p.id for p in plist]))  # type: ignore[attr-defined]
                .order_by(MkaGoalProgramCourse.program_id, MkaGoalProgramCourse.position, MkaGoalProgramCourse.id)  # type: ignore[arg-type]
            )
        ).all():
            program_courses.setdefault(pid, []).append({"course_uuid": uuid, "name": name})
    can_manage = await _can_manage_member_courses(current_user, org_slug, db_session)

    by_dept: dict[str, list[dict]] = {}
    for p in plist:
        rows = target_rows.get(p.id, [])  # type: ignore[arg-type]
        cur_rows = [t for t in rows if t.quarter == cur_q]
        last_rows = [t for t in rows if t.quarter == last_q]
        entry: dict = {
            "program_uuid": p.program_uuid, "name": p.name, "term": p.term, "objective": p.objective,
            "headline": None, "first_snapshot_pending": True, "current_targets": [],
            "last_quarter": last_q, "last_quarter_targets": [],
            "courses": program_courses.get(p.id, []),  # type: ignore[arg-type]
        }
        snap = latest.get(p.id)  # type: ignore[arg-type]
        if snap is not None:
            snapshot_date, cells = snap
            summary = summarize(
                cells,
                [t.milestone_id for t in cur_rows if t.milestone_id is not None],
                [t.assignment_id for t in cur_rows if t.assignment_id is not None],
            )
            entry["headline"] = {"m2": summary["m2"], "m4": summary["m4"], "roster": summary["roster"], "snapshot_date": snapshot_date}
            entry["first_snapshot_pending"] = False
            entry["current_targets"] = _target_status(p, cur_rows, summary, today, today)
        if last_q and last_rows:
            on_date = last_cells.get(p.id)  # type: ignore[arg-type]
            last_summary: Optional[dict] = None
            if on_date is not None:
                cells, recorded = on_date
                last_summary = _finalize(
                    summarize(
                        cells,
                        [t.milestone_id for t in last_rows if t.milestone_id is not None],
                        [t.assignment_id for t in last_rows if t.assignment_id is not None],
                    ),
                    {} if recorded else {"m5": "not_recorded", "m5p": "not_recorded"},
                )
            entry["last_quarter_targets"] = _target_status(p, last_rows, last_summary, ends[last_q - 1], today)
        by_dept.setdefault(p.department, []).append(entry)
    # An admin / national viewer sees every configured department (empty ones too); a department head always sees theirs.
    wanted: list[str] = []
    if scope.kind == "all":
        wanted = [k for k in attrs.get_rules().department_names if k not in EXCLUDED_DEPARTMENTS]
    elif scope.kind == "filtered" and scope.filter_field == "department" and scope.filter_value:
        wanted = [scope.filter_value]
    for slug in wanted:
        if not any(programs.same_department(d, slug) for d in by_dept):
            by_dept[slug] = []
    return [
        {
            "department": d, "department_name": dept_name(d), "can_write": programs.can_write(scope, d),
            "can_manage_member_courses": can_manage, "programs": items,
        }
        for d, items in sorted(by_dept.items(), key=lambda kv: dept_name(kv[0]).lower())
    ]


# --- program CRUD --------------------------------------------------------------------------------------------------


class ProgramIn(BaseModel):
    department: str = Field(..., max_length=100)
    term: str = Field(..., max_length=20)
    name: str = Field(..., max_length=200)
    objective: Optional[str] = Field(None, max_length=4000)
    course_ids: list[int] = Field(default_factory=list, max_length=50)


class ProgramPatch(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    objective: Optional[str] = Field(None, max_length=4000)
    course_ids: Optional[list[int]] = Field(None, max_length=50)


class MilestoneIn(BaseModel):
    name: str = Field(..., max_length=200)
    anchor_activity_id: int


class MilestonePatch(BaseModel):
    name: str = Field(..., max_length=200)


def _milestone_dict(m: MkaGoalMilestone, valid: Optional[bool] = None, anchor_name: Optional[str] = None) -> dict:
    out: dict = {"id": m.id, "name": m.name, "anchor_activity_id": m.anchor_activity_id}
    if valid is not None:
        out["valid"] = valid
        out["anchor_name"] = anchor_name
    return out


@router.post("/programs")
async def api_create_program(
    body: ProgramIn,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await programs.create_program(
        db_session, scope, department=body.department, term=body.term, name=body.name, objective=body.objective,
        course_ids=body.course_ids,
    )
    return _program_dict(program)


@router.get("/programs/{program_uuid}")
async def api_get_program(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    ctx = await _ctx(db_session, program)
    courses = []
    if ctx.course_ids:
        found = {
            cid: (uuid, name)
            for cid, uuid, name in (
                await db_session.execute(select(Course.id, Course.course_uuid, Course.name).where(Course.id.in_(ctx.course_ids)))  # type: ignore[attr-defined]
            ).all()
        }
        courses = [{"course_uuid": found[c][0], "name": found[c][1]} for c in ctx.course_ids if c in found]
    names = {x["activity_id"]: x["name"] for x in ctx.lessons}
    return {
        **_program_dict(program),
        "courses": courses,
        "course_ids": ctx.course_ids,
        "lessons": [
            {k: x[k] for k in ("activity_id", "name", "chapter_name", "course_id", "index")} for x in ctx.lessons
        ],
        "lessons_total": len(ctx.lessons),
        "milestones": [_milestone_dict(m, ctx.valid[m.id], names.get(m.anchor_activity_id)) for m in ctx.milestones],  # type: ignore[index]
        "assessments": ctx.assessments,
        "can_write": programs.can_write(scope, program.department),
        "can_manage_member_courses": await _can_manage_member_courses(current_user, org_slug, db_session),
    }


@router.patch("/programs/{program_uuid}")
async def api_update_program(
    program_uuid: str,
    body: ProgramPatch,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    updated = await programs.update_program(
        db_session, scope, program, name=body.name, objective=body.objective, course_ids=body.course_ids
    )
    return _program_dict(updated)


@router.delete("/programs/{program_uuid}")
async def api_delete_program(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    await programs.delete_program(db_session, scope, program)
    return {"status": "deleted"}


@router.post("/programs/{program_uuid}/copy")
async def api_copy_program(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Copy the program (courses and milestones, not targets) into the following term."""
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    return _program_dict(await programs.copy_to_next_term(db_session, scope, program))


@router.post("/programs/{program_uuid}/milestones")
async def api_add_milestone(
    program_uuid: str,
    body: MilestoneIn,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    return _milestone_dict(
        await programs.add_milestone(db_session, scope, program, name=body.name, anchor_activity_id=body.anchor_activity_id)
    )


@router.patch("/programs/{program_uuid}/milestones/{milestone_id}")
async def api_rename_milestone(
    program_uuid: str,
    milestone_id: int,
    body: MilestonePatch,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    return _milestone_dict(await programs.rename_milestone(db_session, scope, program, milestone_id, body.name))


@router.delete("/programs/{program_uuid}/milestones/{milestone_id}")
async def api_delete_milestone(
    program_uuid: str,
    milestone_id: int,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    await programs.delete_milestone(db_session, scope, program, milestone_id)
    return {"status": "deleted"}


# --- targets -------------------------------------------------------------------------------------------------------


def _target_dict(t: MkaGoalTarget) -> dict:
    return {
        "quarter": t.quarter, "metric": t.metric, "milestone_id": t.milestone_id, "assignment_id": t.assignment_id,
        "value": t.target_value,
    }


@router.get("/programs/{program_uuid}/targets")
async def api_get_targets(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    return [_target_dict(t) for t in await targets.get_targets(db_session, program)]


@router.put("/programs/{program_uuid}/targets")
async def api_put_targets(
    program_uuid: str,
    body: list[targets.TargetIn],
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> list[dict]:
    """Replace the program's whole target set (department head of the program's department, or an admin)."""
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    return [_target_dict(t) for t in await targets.put_targets(db_session, scope, program, body)]


# --- report, series, csv -------------------------------------------------------------------------------------------


@router.get("/programs/{program_uuid}/report")
async def api_report(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    as_of: Optional[date] = Query(None, description="YYYY-MM-DD, defaults to today, never in the future"),
    group_by: GroupBy = Query("region", alias="group"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)  # can_read BEFORE any snapshot or reconstruct read
    today = _today()
    day = _as_of(as_of, today)
    ctx = await _ctx(db_session, program)
    cells, sources = await _load_day(db_session, scope, program, ctx, day, today)
    mids, aids = ctx.milestone_ids, ctx.assessment_ids
    national = _finalize(summarize(cells, mids, aids), sources)
    groups = [_finalize(g, sources) for g in group(cells, group_by, milestone_ids=mids, assessment_ids=aids)]
    q_term, quarter = quarter_of(day)
    # Only the quarter that contains as_of, judged as of that date (never today's clock).
    target_rows = [t for t in await targets.get_targets(db_session, program) if q_term == program.term and t.quarter == quarter]
    body = {
        "program": _program_dict(program),
        "as_of": day.isoformat(),
        "sources": sources,
        "caveats": _caveats(sources),
        "national": _clean(national),
        "groups": [_clean(g) for g in groups],
        "lessons_total": len(ctx.lessons),
        "milestones": [{"id": m.id, "name": m.name, "valid": ctx.valid[m.id]} for m in ctx.milestones],  # type: ignore[index]
        "assessments": ctx.assessments,
        "targets": _target_status(program, target_rows, national, day, today),
    }
    await _audit(db_session, scope, program, len(groups), as_of=day.isoformat(), group=group_by)
    return body


def _quarter_label(i: int) -> str:
    return f"Q{i + 1}"


@router.get("/programs/{program_uuid}/series")
async def api_series(
    program_uuid: str,
    request: Request,
    response: Response,
    org_slug: str = Query(..., description="Org slug"),
    term: Optional[str] = Query(None, max_length=20, description="e.g. 2026-27; defaults to the program's term"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Values at the end of each past quarter of the term, plus today."""
    _no_store(response)
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    try:
        wanted = parse_term(term) if term else program.term
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid term") from None
    if wanted != program.term:  # a program's series is for its own term only
        raise HTTPException(status_code=422, detail="Term does not match the program")
    today = _today()
    ctx = await _ctx(db_session, program)
    mids, aids = ctx.milestone_ids, ctx.assessment_ids

    past = [(_quarter_label(i), d) for i, d in enumerate(quarter_ends(wanted)) if d <= today]
    loaded: dict[str, tuple[list[Cell], dict[str, str]]] = {}
    need_recon: list[tuple[str, date]] = []
    late_ms: dict[str, list[int]] = {}
    for label, d in past:
        snap = await cells_at(db_session, scope, program, d, mids, aids)
        if snap is None:
            need_recon.append((label, d))
        else:
            loaded[label] = snap
            late = [m for m in mids if snap[1].get(f"m1:{m}") == "reconstructed"]
            if late:
                late_ms[label] = late
                need_recon.append((label, d))
    recon: dict[str, list[Cell]] = {}
    if need_recon:
        cutoffs = [cutoff(d) for _l, d in need_recon]
        if len(cutoffs) > MAX_CUTOFFS:  # cannot happen (4 quarters), kept as a guard
            raise HTTPException(status_code=422, detail="Too many points")
        recon = await _reconstruct(db_session, scope, program, ctx, cutoffs, False)

    points: list[dict] = []
    for label, d in past:
        if label in loaded:
            cells, sources = loaded[label]
            if label in late_ms:
                _merge_late(cells, recon[cutoff(d)], late_ms[label])
        else:
            cells, sources = recon[cutoff(d)], _recon_sources(ctx, False)
        points.append(_series_point(label, d, cells, sources, mids, aids))
    today_cutoff = cutoff(today)
    now_cells = (await _reconstruct(db_session, scope, program, ctx, [today_cutoff], True))[today_cutoff]
    points.append(_series_point("Today", today, now_cells, _recon_sources(ctx, True), mids, aids))
    row_count = sum(len(p["by_region"]) for p in points)
    await _audit(db_session, scope, program, row_count, term=wanted, kind="series")
    return {"points": points}


def _series_point(label: str, d: date, cells: list[Cell], sources: dict[str, str], mids: list[int], aids: list[int]) -> dict:
    return {
        "label": label,
        "as_of": d.isoformat(),
        "sources": sources,
        "national": _clean(_finalize(summarize(cells, mids, aids), sources)),
        "by_region": [_clean(_finalize(g, sources)) for g in group(cells, "region", milestone_ids=mids, assessment_ids=aids)],
    }


def _csv_cell(value: Any) -> str:
    """A spreadsheet runs a cell that starts with = + - @ tab or CR as a formula: neutralise it with a leading apostrophe."""
    if value is None:
        return ""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/programs/{program_uuid}/report.csv")
async def api_report_csv(
    program_uuid: str,
    request: Request,
    org_slug: str = Query(..., description="Org slug"),
    as_of: Optional[date] = Query(None, description="YYYY-MM-DD, defaults to today, never in the future"),
    group_by: GroupBy = Query("majlis", alias="group"),
    current_user=Depends(get_authenticated_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    scope = await _scope(request, current_user, org_slug, db_session)
    program = await _program(db_session, scope, program_uuid)
    today = _today()
    day = _as_of(as_of, today)
    ctx = await _ctx(db_session, program)
    cells, sources = await _load_day(db_session, scope, program, ctx, day, today)
    mids, aids = ctx.milestone_ids, ctx.assessment_ids
    groups = [_finalize(g, sources) for g in group(cells, group_by, milestone_ids=mids, assessment_ids=aids)]

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([_csv_cell(c) for c in ["region", "majlis", "roster", "claimed", "not_claimed",
                                            *[f"m1_{m.name}" for m in ctx.milestones], "m2", "m3", "m4", "m5", "m5_scored"]])
    for g in groups:
        writer.writerow([
            _csv_cell(g.get("region", "")), _csv_cell(g.get("majlis", "")), g["roster"], g["claimed"], g["not_claimed"],
            *[_csv_cell(g["m1"].get(m.id)) for m in ctx.milestones],
            _csv_cell(g["m2"]), g["m3"], _csv_cell(g["m4"]), _csv_cell(g["m5"]), g["m5_coverage"]["scored"],
        ])
    await _audit(db_session, scope, program, len(groups), as_of=day.isoformat(), group=group_by, kind="csv")
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Cache-Control": "private, no-store", "Content-Disposition": 'attachment; filename="goals-report.csv"'},
    )
