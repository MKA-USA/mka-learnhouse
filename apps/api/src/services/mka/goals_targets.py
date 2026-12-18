"""MKA fork: department goal targets and on-track status (department goals spec section 6).

Targets are an optional layer: reports never depend on them. A department head writes only their own department's
targets, an admin writes any; everyone else gets the shared ``403 {"detail": "Not allowed"}``. ``put_targets``
replaces the program's whole target set in one transaction.
"""

from __future__ import annotations

import math
from datetime import date
from typing import Optional

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.assignments import Assignment
from src.db.mka_goals import MkaGoalProgram, MkaGoalTarget
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_programs import _now, _require_write, list_milestones, program_course_ids

METRICS = ("M1", "M2", "M3", "M4", "M5", "M5p")
PERCENT_METRICS = ("M1", "M2", "M4", "M5", "M5p")
MAX_TARGETS = 200  # 4 quarters x 6 metrics x (10 milestones or assessments) is about 240 in theory; 200 is generous


class TargetIn(BaseModel):
    quarter: int
    metric: str
    milestone_id: Optional[int] = None
    assignment_id: Optional[int] = None
    value: float


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


async def get_targets(db: AsyncSession, program: MkaGoalProgram) -> list[MkaGoalTarget]:
    rows = await db.execute(
        select(MkaGoalTarget)
        .where(MkaGoalTarget.program_id == program.id)
        .order_by(MkaGoalTarget.quarter, MkaGoalTarget.metric, MkaGoalTarget.id)  # type: ignore[arg-type]
    )
    return list(rows.scalars().all())


async def put_targets(
    db: AsyncSession, scope: Scope, program: MkaGoalProgram, items: list[TargetIn]
) -> list[MkaGoalTarget]:
    """Replace the program's full target set. Validates every item before touching the database."""
    _require_write(scope, program.department)
    if len(items) > MAX_TARGETS:
        raise _unprocessable(f"At most {MAX_TARGETS} targets per program")

    milestone_ids = {m.id for m in await list_milestones(db, program)}
    m5p_ids = {i.assignment_id for i in items if i.metric == "M5p" and i.assignment_id is not None}
    valid_assignments: set[int] = set()
    if m5p_ids:
        course_ids = await program_course_ids(db, program)
        if course_ids:
            rows = await db.execute(
                select(Assignment.id).where(
                    Assignment.id.in_(m5p_ids),  # type: ignore[attr-defined]
                    Assignment.course_id.in_(course_ids),  # type: ignore[attr-defined]
                    Assignment.ungraded.is_not(True),  # type: ignore[attr-defined]
                )
            )
            valid_assignments = {r[0] for r in rows.all()}

    seen: set[tuple] = set()
    for it in items:
        if it.quarter not in (1, 2, 3, 4):
            raise _unprocessable("Quarter must be 1-4")
        if it.metric not in METRICS:
            raise _unprocessable(f"Unknown metric {it.metric!r}")
        if it.metric == "M1":
            if it.milestone_id not in milestone_ids:
                raise _unprocessable("M1 needs a milestone of this program")
        elif it.milestone_id is not None:
            raise _unprocessable("Only M1 takes a milestone")
        if it.metric == "M5p":
            if it.assignment_id not in valid_assignments:
                raise _unprocessable("M5p needs a graded assignment of this program's courses")
        elif it.assignment_id is not None:
            raise _unprocessable("Only M5p takes an assignment")
        if not math.isfinite(it.value):  # inf would make every response that carries the target a 500
            raise _unprocessable("A target must be a finite number")
        if it.metric in PERCENT_METRICS:
            if not (0 <= it.value <= 100):  # also rejects NaN
                raise _unprocessable("A percentage target must be between 0 and 100")
        elif not (it.value >= 0):
            raise _unprocessable("A count target must be 0 or more")
        key = (it.quarter, it.metric, it.milestone_id, it.assignment_id)
        if key in seen:
            raise _unprocessable("Duplicate target")
        seen.add(key)

    now = _now()
    await db.execute(delete(MkaGoalTarget).where(MkaGoalTarget.program_id == program.id))  # type: ignore[arg-type]
    for it in items:
        db.add(MkaGoalTarget(
            program_id=program.id, quarter=it.quarter, metric=it.metric, milestone_id=it.milestone_id,
            assignment_id=it.assignment_id, target_value=float(it.value), updated_by=scope.user_id, updated_at=now,
        ))
    await db.commit()
    return await get_targets(db, program)


def is_closed(eval_day: date, quarter_end: date, real_today: date) -> bool:
    """A quarter's verdict is final (R19) when the date evaluated reaches the quarter end AND that end day has fully
    passed in real time (``quarter_end < real_today``). On the quarter-end day itself the figure is still moving."""
    return eval_day >= quarter_end and quarter_end < real_today


def status(
    target_value: float, actual: Optional[float], *, quarter_end: date, today: date, term_start: date, closed: bool
) -> dict:
    """Target-vs-actual state. ``closed`` (from :func:`is_closed`, decided by the caller): on_track / behind.
    Otherwise pace_ahead / pace_behind against the straight-line pace at ``today`` (the date evaluated).

    ``pace`` is the expected value at ``today`` (rounded to 1 decimal); it is None once the quarter is closed.
    """
    gap = round(actual - target_value, 1) if actual is not None else None
    out: dict = {"target": target_value, "actual": actual, "gap": gap, "pace": None}
    pace = 0.0
    if not closed:
        if today < term_start:
            pace = 0.0
        else:
            span = (quarter_end - term_start).days
            pace = target_value if span <= 0 else target_value * (today - term_start).days / span
        out["pace"] = round(pace, 1)
    if actual is None:
        out["state"] = "no_data"
    elif closed:
        out["state"] = "on_track" if actual >= target_value else "behind"
    else:
        out["state"] = "pace_ahead" if actual >= pace else "pace_behind"
    return out
