"""MKA fork: department goal programs, milestones and default programs (department goals spec sections 3 and 8).

A program groups member-wide courses for ONE department and term. Programs link courses by ``course_id`` only, because
the member-courses PUT replaces ``MkaMemberCourse`` rows. Every id-addressed refusal is the same
``403 {"detail": "Not allowed"}`` so an unknown, foreign or forbidden uuid is indistinguishable.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.mka_goals import (
    MkaGoalMilestone,
    MkaGoalProgram,
    MkaGoalProgramCourse,
    MkaGoalSnapshot,
    MkaGoalTarget,
)
from src.db.mka_member import MkaMemberCourse
from src.services.mka.compliance_scope import Scope, _same
from src.services.mka.goals_calendar import next_term, parse_term, term_of
from src.services.mka.trail_counts import course_activities

MAX_MILESTONES = 10  # coordinator ruling R1: matches the metrics engine cap


def _forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail="Not allowed")


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- scope ---------------------------------------------------------------------------------------------------------


def can_read(scope: Scope, program: MkaGoalProgram) -> bool:
    if scope.kind == "all":
        return True
    if scope.kind == "filtered":
        if scope.filter_field == "department":
            return _same(program.department, scope.filter_value)
        return scope.filter_field in ("region", "majlis")  # programs are org-wide, the rows are restricted later
    return False  # own / none


def same_department(a: str, b: str) -> bool:
    """Case- and punctuation-folded department comparison (public wrapper of the scope helper)."""
    return _same(a, b)


def can_write(scope: Scope, department: str) -> bool:
    if scope.kind == "all":
        return scope.source != "token"
    if scope.kind == "filtered" and scope.filter_field == "department":
        return _same(department, scope.filter_value)
    return False


def _require_write(scope: Scope, department: str) -> None:
    if not can_write(scope, department):
        raise _forbidden()


# --- helpers -------------------------------------------------------------------------------------------------------


async def _validate_courses(
    db: AsyncSession, org_id: int, department: str, course_ids: list[int], keep: frozenset[int] = frozenset()
) -> list[int]:
    """``keep`` are ids already linked to the program: they stay even when no longer member-wide (a program links by
    ``course_id`` precisely so that it survives member-wide edits); only ids new to the program are validated."""
    ids = list(dict.fromkeys(course_ids))  # dedupe, keep order
    if not ids:
        raise _unprocessable("A program needs at least one course")
    rows = (
        await db.execute(
            select(MkaMemberCourse.course_id, MkaMemberCourse.department).where(
                MkaMemberCourse.org_id == org_id, MkaMemberCourse.course_id.in_(ids)  # type: ignore[attr-defined]
            )
        )
    ).all()
    dept_by_course = {cid: dept for cid, dept in rows}
    for cid in ids:
        if cid in keep:
            continue
        if cid not in dept_by_course or not _same(dept_by_course[cid], department):
            raise _unprocessable(f"Course {cid} is not a member-wide course of this department")
    return ids


def _clean_name(name: Optional[str]) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise _unprocessable("Name must not be empty")
    return cleaned


def _check_term(term: str) -> str:
    try:
        return parse_term(term)
    except ValueError as exc:
        raise _unprocessable("Invalid term") from exc


async def program_course_ids(db: AsyncSession, program: MkaGoalProgram) -> list[int]:
    rows = await db.execute(
        select(MkaGoalProgramCourse.course_id)
        .where(MkaGoalProgramCourse.program_id == program.id)
        .order_by(MkaGoalProgramCourse.position, MkaGoalProgramCourse.id)  # type: ignore[arg-type]
    )
    return [r[0] for r in rows.all()]


# --- default programs ----------------------------------------------------------------------------------------------


async def ensure_default_programs(db: AsyncSession, org_id: int, today: date) -> int:
    """One ``auto`` program per member-wide course with a department that no program of this term contains yet."""
    term = term_of(today)
    covered = {
        r[0]
        for r in (
            await db.execute(
                select(MkaGoalProgramCourse.course_id)
                .join(MkaGoalProgram, MkaGoalProgram.id == MkaGoalProgramCourse.program_id)  # type: ignore[arg-type]
                .where(MkaGoalProgram.org_id == org_id, MkaGoalProgram.term == term)
            )
        ).all()
    }
    member_courses = (
        await db.execute(
            select(MkaMemberCourse.course_id, MkaMemberCourse.department, Course.name)
            .join(Course, Course.id == MkaMemberCourse.course_id)  # type: ignore[arg-type]
            .where(MkaMemberCourse.org_id == org_id)
            .order_by(MkaMemberCourse.course_id)  # type: ignore[arg-type]
        )
    ).all()
    created = 0
    now = _now()
    for course_id, department, course_name in member_courses:
        if not (department or "").strip() or course_id in covered:
            continue
        program = MkaGoalProgram(
            org_id=org_id, department=department.strip(), term=term, name=course_name, auto=True,
            created_at=now, updated_at=now,
        )
        db.add(program)
        await db.flush()
        db.add(MkaGoalProgramCourse(program_id=program.id, course_id=course_id, position=0))  # type: ignore[arg-type]
        covered.add(course_id)
        created += 1
    if created:
        await db.commit()
    return created


# --- programs ------------------------------------------------------------------------------------------------------


async def list_programs(db: AsyncSession, scope: Scope, department: Optional[str], term: str) -> list[MkaGoalProgram]:
    stmt = (
        select(MkaGoalProgram)
        .where(MkaGoalProgram.org_id == scope.org_id, MkaGoalProgram.term == term)
        .order_by(MkaGoalProgram.department, MkaGoalProgram.name, MkaGoalProgram.id)  # type: ignore[arg-type]
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [p for p in rows if can_read(scope, p) and (department is None or _same(p.department, department))]


async def get_program(db: AsyncSession, scope: Scope, program_uuid: str) -> MkaGoalProgram:
    program = (
        await db.execute(
            select(MkaGoalProgram).where(MkaGoalProgram.org_id == scope.org_id, MkaGoalProgram.program_uuid == program_uuid)
        )
    ).scalars().first()
    if program is None or not can_read(scope, program):
        raise _forbidden()
    return program


async def create_program(
    db: AsyncSession, scope: Scope, *, department: str, term: str, name: str, objective: Optional[str], course_ids: list[int]
) -> MkaGoalProgram:
    department = (department or "").strip()
    if not department:
        raise _unprocessable("Department must not be empty")
    _require_write(scope, department)
    term = _check_term(term)
    name = _clean_name(name)
    ids = await _validate_courses(db, scope.org_id, department, course_ids)
    now = _now()
    program = MkaGoalProgram(
        org_id=scope.org_id, department=department, term=term, name=name, objective=objective, auto=False,
        created_by=scope.user_id, updated_by=scope.user_id, created_at=now, updated_at=now,
    )
    db.add(program)
    await db.flush()
    for position, cid in enumerate(ids):
        db.add(MkaGoalProgramCourse(program_id=program.id, course_id=cid, position=position))  # type: ignore[arg-type]
    await db.commit()
    await db.refresh(program)
    return program


async def update_program(
    db: AsyncSession,
    scope: Scope,
    program: MkaGoalProgram,
    *,
    name: Optional[str] = None,
    objective: Optional[str] = None,
    course_ids: Optional[list[int]] = None,
) -> MkaGoalProgram:
    _require_write(scope, program.department)
    if name is not None:
        program.name = _clean_name(name)
    if objective is not None:
        program.objective = objective
    if course_ids is not None:
        existing = {
            c.course_id: c
            for c in (
                await db.execute(select(MkaGoalProgramCourse).where(MkaGoalProgramCourse.program_id == program.id))
            ).scalars().all()
        }
        ids = await _validate_courses(db, program.org_id, program.department, course_ids, frozenset(existing))
        for cid, row in existing.items():
            if cid not in ids:
                await db.delete(row)
        await db.flush()
        for position, cid in enumerate(ids):
            if cid in existing:
                existing[cid].position = position
                db.add(existing[cid])
            else:
                db.add(MkaGoalProgramCourse(program_id=program.id, course_id=cid, position=position))  # type: ignore[arg-type]
    program.updated_by = scope.user_id
    program.updated_at = _now()
    db.add(program)
    await db.commit()
    await db.refresh(program)
    return program


async def delete_program(db: AsyncSession, scope: Scope, program: MkaGoalProgram) -> None:
    _require_write(scope, program.department)
    pid = program.id
    # explicit child deletes: SQLite test engines do not enforce ON DELETE CASCADE
    for model in (MkaGoalSnapshot, MkaGoalTarget, MkaGoalMilestone, MkaGoalProgramCourse):
        await db.execute(delete(model).where(model.program_id == pid))  # type: ignore[attr-defined]
    await db.execute(delete(MkaGoalProgram).where(MkaGoalProgram.id == pid))  # type: ignore[arg-type]
    await db.commit()


async def copy_to_next_term(db: AsyncSession, scope: Scope, program: MkaGoalProgram) -> MkaGoalProgram:
    """Copy courses and milestones (not targets) into the following term; 409 when that term already has the name."""
    _require_write(scope, program.department)
    term = next_term(program.term)
    clash = (
        await db.execute(
            select(MkaGoalProgram).where(
                MkaGoalProgram.org_id == program.org_id, MkaGoalProgram.department == program.department,
                MkaGoalProgram.term == term,
            )
        )
    ).scalars().all()
    if any((p.name or "").strip().casefold() == (program.name or "").strip().casefold() for p in clash):
        raise HTTPException(status_code=409, detail="A program with this name already exists in the next term")
    now = _now()
    copy = MkaGoalProgram(
        org_id=program.org_id, department=program.department, term=term, name=program.name, objective=program.objective,
        auto=False, created_by=scope.user_id, updated_by=scope.user_id, created_at=now, updated_at=now,
    )
    db.add(copy)
    await db.flush()
    for position, cid in enumerate(await program_course_ids(db, program)):
        db.add(MkaGoalProgramCourse(program_id=copy.id, course_id=cid, position=position))  # type: ignore[arg-type]
    for m in await list_milestones(db, program):
        db.add(MkaGoalMilestone(program_id=copy.id, name=m.name, anchor_activity_id=m.anchor_activity_id, created_at=now))  # type: ignore[arg-type]
    await db.commit()
    await db.refresh(copy)
    return copy


# --- lessons and milestones ----------------------------------------------------------------------------------------


async def program_lessons(
    db: AsyncSession, program: MkaGoalProgram, course_ids: Optional[list[int]] = None
) -> list[dict]:
    """Published lessons of the program's courses: courses in ``position`` order, ``index`` runs 0.. across all of them.

    Pass ``course_ids`` (from ``program_course_ids``) to skip re-reading them.
    """
    lessons: list[dict] = []
    for course_id in course_ids if course_ids is not None else await program_course_ids(db, program):
        for a in await course_activities(db, course_id, program.org_id):
            lessons.append({
                "activity_id": a["activity_id"], "activity_uuid": a["activity_uuid"], "name": a["name"],
                "chapter_name": a["chapter_name"], "course_id": course_id, "index": len(lessons),
            })
    return lessons


def milestone_prefix(lessons: list[dict], milestone: MkaGoalMilestone) -> Optional[list[int]]:
    """Activity ids of every lesson up to and including the anchor, or None when the anchor is no longer a lesson."""
    anchor = next((x for x in lessons if x["activity_id"] == milestone.anchor_activity_id), None)
    if anchor is None:
        return None
    return [x["activity_id"] for x in lessons if x["index"] <= anchor["index"]]


async def list_milestones(db: AsyncSession, program: MkaGoalProgram) -> list[MkaGoalMilestone]:
    rows = await db.execute(
        select(MkaGoalMilestone).where(MkaGoalMilestone.program_id == program.id).order_by(MkaGoalMilestone.id)  # type: ignore[arg-type]
    )
    return list(rows.scalars().all())


async def _milestone_of(db: AsyncSession, program: MkaGoalProgram, milestone_id: int) -> MkaGoalMilestone:
    m = await db.get(MkaGoalMilestone, milestone_id)
    if m is None or m.program_id != program.id:
        raise _forbidden()
    return m


async def add_milestone(
    db: AsyncSession, scope: Scope, program: MkaGoalProgram, *, name: str, anchor_activity_id: int
) -> MkaGoalMilestone:
    _require_write(scope, program.department)
    name = _clean_name(name)
    if anchor_activity_id not in {x["activity_id"] for x in await program_lessons(db, program)}:
        raise _unprocessable("Anchor lesson is not in this program")
    if len(await list_milestones(db, program)) >= MAX_MILESTONES:
        raise _unprocessable(f"A program can have at most {MAX_MILESTONES} milestones")
    milestone = MkaGoalMilestone(program_id=program.id, name=name, anchor_activity_id=anchor_activity_id, created_at=_now())  # type: ignore[arg-type]
    db.add(milestone)
    await db.commit()
    await db.refresh(milestone)
    return milestone


async def rename_milestone(
    db: AsyncSession, scope: Scope, program: MkaGoalProgram, milestone_id: int, name: str
) -> MkaGoalMilestone:
    _require_write(scope, program.department)
    milestone = await _milestone_of(db, program, milestone_id)
    milestone.name = _clean_name(name)
    db.add(milestone)
    await db.commit()
    await db.refresh(milestone)
    return milestone


async def delete_milestone(db: AsyncSession, scope: Scope, program: MkaGoalProgram, milestone_id: int) -> None:
    _require_write(scope, program.department)
    milestone = await _milestone_of(db, program, milestone_id)
    await db.execute(delete(MkaGoalTarget).where(MkaGoalTarget.milestone_id == milestone.id))  # type: ignore[arg-type]
    await db.delete(milestone)
    await db.commit()
