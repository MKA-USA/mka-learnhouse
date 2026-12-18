"""MKA fork: department goals metrics engine (spec section 5).

Reconstructs per-(region, majlis) metric cells across multiple cutoff dates with a FIXED number of SQL queries
regardless of roster size. Four queries cover roster, completion (conditional), and scores (conditional); lesson
discovery is bounded by the program's course count, not the member count.

Completion is derived from ``trail_step`` rows with ``complete=true``, counted as distinct activity ids per user. The
completion query is ONE grouped statement using ``COUNT(DISTINCT CASE WHEN ... END)`` per (cutoff) and per
(milestone, cutoff), so the database aggregates and the row count is one per member, not one per step.
Cutoff comparison is a plain string ``creation_date < cutoff`` (both sides are ``YYYY-MM-DD HH:MM:SS`` strings;
no casting; SQLite and Postgres both support COUNT(DISTINCT expr)). Scores come from ``assignment_user_submission`` rows with
``submission_status = GRADED`` for graded assignments in the program's courses; percent is ``grade / sum_max * 100``
clamped to [0, 100], and a member's score is the mean across their graded submissions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import and_, case, distinct, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
)
from src.db.mka_goals import MkaGoalProgram
from src.db.mka_member import MkaMember
from src.db.trail_steps import TrailStep
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_programs import (
    list_milestones,
    milestone_prefix,
    program_course_ids,
    program_lessons,
)
from src.services.mka.member_reports import _scope_clauses

MAX_CUTOFFS = 5
MAX_MILESTONES = 10


@dataclass
class Cell:
    region: str
    majlis: str
    roster: int = 0
    claimed: int = 0
    unconfirmed: int = 0
    not_started: int = 0
    in_progress: int = 0
    completed: int = 0
    lessons_done_sum: int = 0
    progress_sum: float = 0.0
    lesson_count: int = 0
    milestones: dict[int, int] = field(default_factory=dict)
    scored_count: int = 0
    score_sum: float = 0.0
    passed: dict[int, int] = field(default_factory=dict)


# --- completion query ----------------------------------------------------------------------------------------------


async def _completion_data(
    db: AsyncSession,
    user_ids: list[int],
    lesson_ids: list[int],
    valid_milestones: list[tuple[int, list[int]]],
    cutoffs: list[str],
) -> dict[int, dict]:
    """ONE grouped query: per user, distinct completed lessons per cutoff and per (milestone, cutoff).

    Returns ``{user_id: {"total": {cutoff: n}, "milestones": {mid: {cutoff: n}}}}``.
    """
    columns = []
    total_labels: dict[str, str] = {}
    for ci, c in enumerate(cutoffs):
        label = f"t_{ci}"
        total_labels[label] = c
        columns.append(func.count(distinct(case((TrailStep.creation_date < c, TrailStep.activity_id)))).label(label))
    ms_labels: dict[str, tuple[int, str]] = {}
    for mid, pfx in valid_milestones:
        for ci, c in enumerate(cutoffs):
            label = f"m_{mid}_{ci}"
            ms_labels[label] = (mid, c)
            columns.append(
                func.count(
                    distinct(case((and_(TrailStep.activity_id.in_(pfx), TrailStep.creation_date < c), TrailStep.activity_id)))
                ).label(label)
            )

    result = await db.execute(
        select(TrailStep.user_id, *columns)
        .where(
            TrailStep.complete.is_(True),
            TrailStep.user_id.in_(user_ids),
            TrailStep.activity_id.in_(lesson_ids),
        )
        .group_by(TrailStep.user_id)
    )

    out: dict[int, dict] = {}
    for row in result.mappings().all():
        milestone_data: dict[int, dict[str, int]] = {}
        for label, (mid, c) in ms_labels.items():
            milestone_data.setdefault(mid, {})[c] = row[label]
        out[row["user_id"]] = {
            "total": {c: row[label] for label, c in total_labels.items()},
            "milestones": milestone_data,
        }
    return out


# --- score query ---------------------------------------------------------------------------------------------------


async def _score_data(
    db: AsyncSession, course_ids: list[int], user_ids: list[int]
) -> tuple[dict[int, float], dict[int, set[int]]]:
    """One query: per-user mean score (%) and per-assignment pass flags.

    Only ``GRADED`` submissions for non-ungraded assignments in the program's courses.
    Returns ``({user_id: mean_percent}, {assignment_id: {user_ids that passed}})``.
    """
    task_sum = (
        select(
            AssignmentTask.assignment_id.label("assignment_id"),
            func.sum(AssignmentTask.max_grade_value).label("sum_max"),
        )
        .group_by(AssignmentTask.assignment_id)
        .subquery()
    )

    result = await db.execute(
        select(
            AssignmentUserSubmission.user_id,
            AssignmentUserSubmission.assignment_id,
            AssignmentUserSubmission.grade,
            Assignment.pass_threshold_percentage,
            task_sum.c.sum_max,
        )
        .join(Assignment, Assignment.id == AssignmentUserSubmission.assignment_id)
        .join(task_sum, task_sum.c.assignment_id == Assignment.id)
        .where(
            AssignmentUserSubmission.submission_status == AssignmentUserSubmissionStatus.GRADED,
            AssignmentUserSubmission.user_id.in_(user_ids),
            Assignment.course_id.in_(course_ids),
            Assignment.ungraded.is_not(True),  # NULL counts as graded (upstream treats None as graded)
            task_sum.c.sum_max > 0,
        )
    )

    user_scores: dict[int, list[float]] = {}
    passed: dict[int, set[int]] = {}
    for uid, aid, grade, threshold, sum_max in result.all():
        if sum_max is None or sum_max <= 0:
            continue
        pct = min(max(grade * 100.0 / sum_max, 0), 100)
        user_scores.setdefault(uid, []).append(pct)
        if pct >= (threshold if threshold is not None else 50):
            passed.setdefault(aid, set()).add(uid)

    means = {uid: sum(vals) / len(vals) for uid, vals in user_scores.items() if vals}
    return means, passed


# --- public API ----------------------------------------------------------------------------------------------------


async def reconstruct(
    db: AsyncSession,
    scope: Scope,
    program: MkaGoalProgram,
    cutoffs: list[str],
    *,
    with_scores: bool,
    course_ids: list[int] | None = None,
    lessons: list[dict] | None = None,
    milestones: list | None = None,
) -> dict[str, list[Cell]]:
    """Per-cutoff lists of per-(region, majlis) cells. Fixed query count regardless of roster size.

    Scores are current values, not as-of values: pass ``with_scores=True`` only for today's cutoff.
    A caller that already loaded the program's ``course_ids``, ``lessons`` and ``milestones`` passes them in to skip
    those reads (the router does, so a report never loads them twice).
    """
    if len(cutoffs) > MAX_CUTOFFS:
        raise HTTPException(status_code=422, detail=f"Too many cutoffs (max {MAX_CUTOFFS})")

    if course_ids is None:
        course_ids = await program_course_ids(db, program)
    if lessons is None:
        lessons = await program_lessons(db, program, course_ids)
    if milestones is None:
        milestones = await list_milestones(db, program)

    valid_ms: list[tuple[int, list[int]]] = []
    for m in milestones:
        pfx = milestone_prefix(lessons, m)
        if pfx is not None:
            valid_ms.append((m.id, pfx))
    if len(valid_ms) > MAX_MILESTONES:
        raise HTTPException(status_code=422, detail=f"Too many valid milestones (max {MAX_MILESTONES})")

    roster = (
        await db.execute(
            select(MkaMember)
            .where(MkaMember.org_id == program.org_id, MkaMember.active.is_(True), *_scope_clauses(scope))
            .order_by(MkaMember.id)
        )
    ).scalars().all()

    lesson_ids = [x["activity_id"] for x in lessons]
    lesson_count = len(lesson_ids)
    linked_ids = [m.user_id for m in roster if m.user_id is not None]

    comp: dict[int, dict] = {}
    if linked_ids and lesson_ids:
        comp = await _completion_data(db, linked_ids, lesson_ids, valid_ms, cutoffs)

    scores: dict[int, float] = {}
    passed_data: dict[int, set[int]] = {}
    if with_scores:
        if course_ids and linked_ids:
            scores, passed_data = await _score_data(db, course_ids, linked_ids)

    result: dict[str, list[Cell]] = {c: [] for c in cutoffs}
    cell_map: dict[str, dict[tuple[str, str], Cell]] = {c: {} for c in cutoffs}

    for m in roster:
        for c in cutoffs:
            key = (m.region, m.majlis)
            if key not in cell_map[c]:
                cell_map[c][key] = Cell(
                    region=m.region,
                    majlis=m.majlis,
                    lesson_count=lesson_count,
                    milestones={mid: 0 for mid, _ in valid_ms},
                )
                result[c].append(cell_map[c][key])
            cell = cell_map[c][key]

            cell.roster += 1
            if m.user_id is not None:
                cell.claimed += 1
            if m.user_id is not None and m.link_status == "provisional":
                cell.unconfirmed += 1

            done = comp.get(m.user_id, {}).get("total", {}).get(c, 0) if m.user_id is not None else 0

            if m.user_id is None:
                pass  # not_claimed: counted via roster - claimed
            elif lesson_count > 0 and done >= lesson_count:
                cell.completed += 1
            elif done > 0:
                cell.in_progress += 1
            else:
                cell.not_started += 1

            cell.lessons_done_sum += done
            cell.progress_sum += done / lesson_count if lesson_count > 0 else 0

            for mid, pfx in valid_ms:
                ms_done = comp.get(m.user_id, {}).get("milestones", {}).get(mid, {}).get(c, 0) if m.user_id is not None else 0
                if ms_done >= len(pfx):
                    cell.milestones[mid] = cell.milestones.get(mid, 0) + 1

            if m.user_id is not None and m.user_id in scores:
                cell.scored_count += 1
                cell.score_sum += scores[m.user_id]

            for aid, uids in passed_data.items():
                if m.user_id is not None and m.user_id in uids:
                    cell.passed[aid] = cell.passed.get(aid, 0) + 1

    return result


def summarize(cells: list[Cell], milestone_ids: list[int], assessment_ids: list[int]) -> dict:
    """Aggregate cells into one summary dict with the standard metric keys."""
    roster = sum(c.roster for c in cells)
    claimed = sum(c.claimed for c in cells)
    not_claimed = roster - claimed
    unconfirmed = sum(c.unconfirmed for c in cells)
    not_started = sum(c.not_started for c in cells)
    in_progress = sum(c.in_progress for c in cells)
    completed = sum(c.completed for c in cells)
    lesson_count = cells[0].lesson_count if cells else 0
    lessons_done_sum = sum(c.lessons_done_sum for c in cells)
    progress_sum = sum(c.progress_sum for c in cells)
    scored_count = sum(c.scored_count for c in cells)
    score_sum = sum(c.score_sum for c in cells)

    def _pct(num: float, den: int) -> float | None:
        if den == 0 or lesson_count == 0:
            return None
        return round(num / den * 100, 1)

    m1: dict[int, float | None] = {}
    for mid in milestone_ids:
        total = sum(c.milestones.get(mid, 0) for c in cells)
        if roster == 0 or lesson_count == 0:
            m1[mid] = None
        elif any(mid in c.milestones for c in cells):  # valid milestone (cells seed it with 0)
            m1[mid] = round(total / roster * 100, 1)
        else:  # invalid or unknown milestone
            m1[mid] = None

    out: dict = {
        "roster": roster,
        "claimed": claimed,
        "not_claimed": not_claimed,
        "unconfirmed": unconfirmed,
        "not_started": not_started,
        "in_progress": in_progress,
        "completed": completed,
        "lesson_count": lesson_count,
        "m1": m1,
        "m2": _pct(completed, roster),
        "m3": lessons_done_sum,
        "m4": _pct(progress_sum, roster),
        "avg_progress_claimed": round(progress_sum / claimed * 100, 1) if claimed > 0 and lesson_count > 0 else None,
    }

    if scored_count > 0:
        out["m5"] = round(score_sum / scored_count, 1)
    else:
        out["m5"] = None
    out["m5_coverage"] = {"scored": scored_count, "roster": roster}

    m5p: dict[int, float | None] = {}
    for aid in assessment_ids:
        total = sum(c.passed.get(aid, 0) for c in cells)
        m5p[aid] = round(total / roster * 100, 1) if roster > 0 else None
    out["m5p"] = m5p

    return out


def group(
    cells: list[Cell],
    by: Literal["national", "region", "majlis"],
    *,
    milestone_ids: list[int],
    assessment_ids: list[int],
) -> list[dict]:
    """Group cells and summarize each group. Output sorted by region then majlis."""
    if by == "national":
        return [{**summarize(cells, milestone_ids, assessment_ids)}]

    buckets: dict[tuple, list[Cell]] = {}
    for c in cells:
        key: tuple
        if by == "region":
            key = (c.region,)
        else:
            key = (c.region, c.majlis)
        buckets.setdefault(key, []).append(c)

    out: list[dict] = []
    for key in sorted(buckets):
        s = summarize(buckets[key], milestone_ids, assessment_ids)
        s["region"] = key[0]
        if by == "majlis":
            s["majlis"] = key[1]
        out.append(s)
    return out
