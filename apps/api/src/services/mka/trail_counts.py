"""MKA fork: published-lesson step counts, shared by the officeholder compliance read model and the member-wide
reports.

``TrailRun.status`` can be stale, so completion is always derived from step counts: the distinct published activities a
user has completed in a course, against the distinct published activities the course has. Both queries are grouped
set-based reads (no per-user queries).

``compliance.py`` needs several courses at once, the sign-off / contact-check activities left out, and the date of the
last step; the member reports need one course and plain counts. The ``*_rows`` / ``*_by_course`` functions are the
general form, :func:`total_steps` and :func:`count_completed_steps` the single-course convenience forms.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from sqlalchemy import distinct, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.chapter_activities import ChapterActivity
from src.db.trail_steps import TrailStep


def _lesson_filter(exclude_activity_ids: Iterable[int]) -> list:
    excluded = list(exclude_activity_ids)
    return [Activity.id.not_in(excluded)] if excluded else []  # type: ignore[attr-defined]


async def total_steps_by_course(
    db: AsyncSession, course_ids: list[int], org_id: Optional[int] = None, exclude_activity_ids: Iterable[int] = ()
) -> dict[int, int]:
    """``{course_id: n published lessons}`` (courses without any are absent)."""
    where: list[Any] = [
        ChapterActivity.course_id.in_(course_ids),  # type: ignore[attr-defined]
        Activity.published.is_(True),  # type: ignore[attr-defined]
        *_lesson_filter(exclude_activity_ids),
    ]
    if org_id is not None:
        where.append(ChapterActivity.org_id == org_id)
    return {
        cid: n
        for cid, n in (
            await db.execute(
                select(ChapterActivity.course_id, func.count(distinct(ChapterActivity.activity_id)))
                .join(Activity, Activity.id == ChapterActivity.activity_id)
                .where(*where)
                .group_by(ChapterActivity.course_id)
            )
        ).all()
    }


async def completed_step_rows(
    db: AsyncSession, course_ids: list[int], users: Any, org_id: Optional[int] = None,
    exclude_activity_ids: Iterable[int] = (),
) -> list[tuple[int, int, int, Any]]:
    """``(user_id, course_id, n completed published lessons, date of the latest step)`` for every user in ``users``
    (a list of ids or a ``SELECT id`` subquery) with at least one completed step."""
    where: list[Any] = [
        TrailStep.complete.is_(True),  # type: ignore[attr-defined]
        Activity.published.is_(True),  # type: ignore[attr-defined]
        TrailStep.course_id.in_(course_ids),  # type: ignore[attr-defined]
        TrailStep.user_id.in_(users),  # type: ignore[attr-defined]
        *_lesson_filter(exclude_activity_ids),
    ]
    if org_id is not None:
        where.append(TrailStep.org_id == org_id)
    rows = (
        await db.execute(
            select(
                TrailStep.user_id, TrailStep.course_id,
                func.count(distinct(TrailStep.activity_id)), func.max(TrailStep.creation_date),
            )
            .join(
                ChapterActivity,
                (ChapterActivity.activity_id == TrailStep.activity_id) & (ChapterActivity.course_id == TrailStep.course_id),
            )
            .join(Activity, Activity.id == TrailStep.activity_id)
            .where(*where)
            .group_by(TrailStep.user_id, TrailStep.course_id)
        )
    ).all()
    return [tuple(r) for r in rows]  # type: ignore[misc]


async def total_steps(db: AsyncSession, course_id: int) -> int:
    """Published lessons in one course."""
    return (await total_steps_by_course(db, [course_id])).get(course_id, 0)


async def count_completed_steps(db: AsyncSession, course_id: int, user_ids: list[int]) -> dict[int, int]:
    """``{user_id: n completed published lessons}`` in one course; users with none are absent. One query."""
    if not user_ids:
        return {}
    return {uid: n for uid, _cid, n, _last in await completed_step_rows(db, [course_id], list(user_ids))}
