"""MKA fork: member-wide course reports (member roster, Tasks 7 and 9).

Denominator: ``mka_member`` rows with ``active=true`` in the viewer's scope. Per member, for ONE member-wide course:

* ``not_claimed``  active roster row with no linked account;
* ``not_started`` / ``in_progress`` / ``completed``  a linked member, by completed published-lesson steps against the
  course's published lessons (``trail_counts``, the same counting the officeholder compliance read model uses:
  ``completed`` = all lessons done, ``in_progress`` = at least one, else ``not_started``).

Scope (decided by ``compliance_scope.resolve_scope``, the same resolver the compliance reports use) limits the members
and sets how much identity each ``rows`` entry carries. The server enforces the tiers; the client never filters:

* ``filtered`` majlis (majlis Qaid)      ``first_name``, ``last_name``, ``amc_id``, ``email``, ``claimed``, ``confirmed``;
* ``filtered`` region (regional Qaid)    ``first_name``, ``last_initial``, ``amc_id``;
* ``all`` (national / admin) and ``filtered`` department (department head: all members, only for courses whose
  member-wide setting names that department, 403 otherwise)   ``first_name``, ``amc_id``;
* ``all`` with source ``token`` (an org API token with read rights, its own org only)  rollups and lessons ONLY: no
  ``rows`` key at all, so no name, AMC ID, email, user id or Salesforce id (``member_identity.rollups_only``);
* ``own`` / ``none``                     403.

The tiers live in ``member_identity`` (the Qaid queue uses them too; it adds the roster email for the majlis tier on
unclaimed / pending rows only). A provisional link (a self-claim a Qaid has not
confirmed yet) counts as linked everywhere (the endpoint auto-confirms stale ones first); rollups add ``unconfirmed`` (those links) and ``claimed`` (incl. them), and
only majlis-tier rows carry ``confirmed``.

``last_name`` / ``email`` / ``user_id`` / ``sf_contact_id`` never leave the majlis tier. ``lessons`` breaks the course down
per published lesson (completions and rate against the whole visible active roster, by region and by majlis).

A course that is not member-wide (or is not this org's) is a 404. ``member_report`` runs 5 queries however many members
there are (members, lesson total, completed-step counts, lesson list, completions per lesson).
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from sqlalchemy import false, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.mka_member import MkaMember, MkaMemberCourse
from src.services.mka import trail_counts
from src.services.mka.compliance_scope import Scope, require_national_roster, uuid_candidates
from src.services.mka.member_identity import is_majlis_tier, rollups_only, tier_identity

STATES = ("not_claimed", "not_started", "in_progress", "completed")
MEMBER_COLUMNS = {"region": MkaMember.region, "majlis": MkaMember.majlis}


def require_report_viewer(scope: Scope) -> None:
    """Whole-org (``all``, national tier only) and filtered viewers may read member reports; everybody else gets 403.
    An org API token is the one explicit exception: ``resolve_scope`` has already checked its read rights and its org, and
    :func:`member_report` serves it rollups only (``member_identity.rollups_only``)."""
    if scope.kind not in ("all", "filtered"):
        raise HTTPException(status_code=403, detail="Member report access required")
    if rollups_only(scope):
        return
    require_national_roster(scope, "Member report access required")


def _same(a: Optional[str], b: Optional[str]) -> bool:
    return (a or "").strip().casefold() == (b or "").strip().casefold() != ""


async def resolve_report_course(db: AsyncSession, scope: Scope, course_uuid: str) -> tuple[MkaMemberCourse, Course]:
    """The member-wide course for a viewer. 404 for a course that is not member-wide in this org (same answer for
    'missing' and 'other org'); 403 when a department viewer asks for another department's (or a general) course."""
    require_report_viewer(scope)
    row = (
        await db.execute(
            select(MkaMemberCourse, Course)
            .join(Course, Course.id == MkaMemberCourse.course_id)
            .where(
                MkaMemberCourse.org_id == scope.org_id,
                Course.org_id == scope.org_id,
                Course.course_uuid.in_(uuid_candidates(course_uuid)),  # type: ignore[attr-defined]
            )
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Course not found")
    link, course = row
    if scope.kind == "filtered" and scope.filter_field == "department" and not _same(link.department, scope.filter_value):
        raise HTTPException(status_code=403, detail="Not allowed")
    return link, course


async def viewer_courses(db: AsyncSession, scope: Scope) -> list[dict]:
    """The member-wide courses this viewer may open a report for (a department viewer: only their department's)."""
    require_report_viewer(scope)
    rows = (
        await db.execute(
            select(MkaMemberCourse, Course)
            .join(Course, Course.id == MkaMemberCourse.course_id)
            .where(MkaMemberCourse.org_id == scope.org_id, Course.org_id == scope.org_id)
            .order_by(Course.name, MkaMemberCourse.id)  # type: ignore[arg-type]
        )
    ).all()
    dept = scope.kind == "filtered" and scope.filter_field == "department"
    return [
        {"course_uuid": c.course_uuid, "name": c.name, "department": link.department}
        for link, c in rows
        if not dept or _same(link.department, scope.filter_value)
    ]


def _scope_clauses(scope: Scope) -> list:
    """Member filter of the viewer: region / majlis match case- and space-insensitively (as the compliance roster
    filter does). A department filter limits courses, not members. An unknown field or empty value fails closed."""
    if scope.kind != "filtered" or scope.filter_field == "department":
        return []
    column = MEMBER_COLUMNS.get(scope.filter_field or "")
    wanted = (scope.filter_value or "").strip().casefold()
    if column is None or not wanted:
        return [false()]
    return [func.lower(func.trim(column)) == wanted]


def _state(user_id: Optional[int], done: int, total: int) -> str:
    if user_id is None:
        return "not_claimed"
    if total > 0 and done >= total:
        return "completed"
    return "in_progress" if done > 0 else "not_started"


def _bucket() -> dict:
    return {"total": 0, **{s: 0 for s in STATES}, "unconfirmed": 0}


def _finish(bucket: dict) -> dict:
    total = bucket["total"]
    bucket["claimed"] = total - bucket["not_claimed"]  # provisional links included
    bucket["claim_rate"] = round(bucket["claimed"] / total, 4) if total else 0.0
    return bucket


def _rolled(groups: dict[tuple, dict], keys: tuple[str, ...]) -> list[dict]:
    return [_finish({**dict(zip(keys, key)), **bucket}) for key, bucket in sorted(groups.items())]


def _identity(scope: Scope, m) -> dict:
    """The identity fields of one row, by the viewer's tier (see the module docstring)."""
    out = tier_identity(scope, m)
    if is_majlis_tier(scope):
        out["email"] = m.sf_email
        out["claimed"] = m.user_id is not None
        out["confirmed"] = m.user_id is not None and m.link_status != "provisional"
    return out


async def member_report(db: AsyncSession, scope: Scope, course: Course) -> dict:
    """The report for one member-wide course. The caller has resolved the course with :func:`resolve_report_course`."""
    require_report_viewer(scope)
    members = (
        await db.execute(
            select(
                MkaMember.id, MkaMember.first_name, MkaMember.last_name, MkaMember.amc_id, MkaMember.sf_email,
                MkaMember.majlis, MkaMember.region, MkaMember.user_id, MkaMember.link_status,
            )
            .where(MkaMember.org_id == scope.org_id, MkaMember.active.is_(True), *_scope_clauses(scope))  # type: ignore[attr-defined]
            .order_by(MkaMember.id)  # type: ignore[arg-type]
        )
    ).all()
    org_id, course_id = int(scope.org_id), int(course.id)  # type: ignore[arg-type]
    total = await trail_counts.total_steps(db, course_id, org_id)
    linked = [m.user_id for m in members if m.user_id is not None]
    done = await trail_counts.count_completed_steps(db, course_id, linked, org_id)
    activities = await trail_counts.course_activities(db, course_id, org_id)
    by_activity = await trail_counts.completed_by_activity(db, course_id, linked, org_id)

    overall = _bucket()
    by_region: dict[tuple, dict] = {}
    by_majlis: dict[tuple, dict] = {}
    rows = []
    for m in members:
        n_done = done.get(m.user_id, 0) if m.user_id is not None else 0
        state = _state(m.user_id, n_done, total)
        provisional = m.user_id is not None and m.link_status == "provisional"
        for bucket in (overall, by_region.setdefault((m.region,), _bucket()), by_majlis.setdefault((m.region, m.majlis), _bucket())):
            bucket["total"] += 1
            bucket[state] += 1
            bucket["unconfirmed"] += provisional
        rows.append({
            "member_id": m.id, "state": state, "steps_done": n_done, "steps_total": total,
            "majlis": m.majlis, "region": m.region, **_identity(scope, m),
        })

    roster = len(members)
    lessons = []
    for act in activities:
        finished = by_activity.get(act["activity_id"], set())
        lesson_by_region = {r: 0 for (r,) in by_region}
        lesson_by_majlis = {mj: 0 for (_r, mj) in by_majlis}
        completed = 0
        for m in members:
            if m.user_id is not None and m.user_id in finished:
                completed += 1
                lesson_by_region[m.region] += 1
                lesson_by_majlis[m.majlis] += 1
        lessons.append({
            "activity_uuid": act["activity_uuid"], "name": act["name"], "chapter": act["chapter_name"],
            "completed": completed, "completion_rate": round(completed / roster, 4) if roster else 0.0,
            "by_region": lesson_by_region, "by_majlis": lesson_by_majlis,
        })

    out = {
        "course": {"course_uuid": course.course_uuid, "name": course.name, "lessons_total": total},
        "rollup": {
            "overall": _finish(overall),
            "by_region": _rolled(by_region, ("region",)),
            "by_majlis": _rolled(by_majlis, ("region", "majlis")),
        },
        "lessons": lessons,
    }
    if not rollups_only(scope):  # an API token gets the rollup and lessons only, never row-level data
        out["rows"] = rows
    return out
