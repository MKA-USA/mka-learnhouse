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
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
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


async def total_steps(db: AsyncSession, course_id: int, org_id: Optional[int] = None) -> int:
    """Published lessons in one course."""
    return (await total_steps_by_course(db, [course_id], org_id)).get(course_id, 0)


async def count_completed_steps(
    db: AsyncSession, course_id: int, user_ids: list[int], org_id: Optional[int] = None
) -> dict[int, int]:
    """``{user_id: n completed published lessons}`` in one course; users with none are absent. One query."""
    if not user_ids:
        return {}
    return {uid: n for uid, _cid, n, _last in await completed_step_rows(db, [course_id], list(user_ids), org_id)}


async def course_activities(db: AsyncSession, course_id: int, org_id: Optional[int] = None) -> list[dict]:
    """The published lessons of one course in course order (chapter order, then lesson order), one query.
    ``[{activity_id, activity_uuid, name, chapter_name, order}]``; ``order`` is the 0-based position in that sequence."""
    where: list[Any] = [ChapterActivity.course_id == course_id, Activity.published.is_(True)]  # type: ignore[attr-defined]
    if org_id is not None:
        where.append(ChapterActivity.org_id == org_id)
    rows = (
        await db.execute(
            select(Activity.id, Activity.activity_uuid, Activity.name, Chapter.name)
            .select_from(ChapterActivity)
            .join(Activity, Activity.id == ChapterActivity.activity_id)
            .outerjoin(Chapter, Chapter.id == ChapterActivity.chapter_id)
            .outerjoin(
                CourseChapter,
                (CourseChapter.chapter_id == ChapterActivity.chapter_id) & (CourseChapter.course_id == ChapterActivity.course_id),
            )
            .where(*where)
            .order_by(
                CourseChapter.order.asc().nulls_last(),  # type: ignore[attr-defined]
                ChapterActivity.chapter_id, ChapterActivity.order, Activity.id,  # type: ignore[arg-type]
            )
        )
    ).all()
    seen: set[int] = set()
    out: list[dict] = []
    for aid, uuid, name, chapter_name in rows:
        if aid in seen:  # an activity listed twice in a course counts once
            continue
        seen.add(aid)
        out.append({"activity_id": aid, "activity_uuid": uuid, "name": name, "chapter_name": chapter_name, "order": len(out)})
    return out


async def completed_by_activity(
    db: AsyncSession, course_id: int, user_ids: Any, org_id: Optional[int] = None
) -> dict[int, set[int]]:
    """``{activity_id: {user_id, ...}}`` of who completed each published lesson of one course (same rules as
    :func:`completed_step_rows`: only published lessons that are still in the course). One query."""
    ids = list(user_ids)
    if not ids:
        return {}
    where: list[Any] = [
        TrailStep.complete.is_(True),  # type: ignore[attr-defined]
        Activity.published.is_(True),  # type: ignore[attr-defined]
        TrailStep.course_id == course_id,
        TrailStep.user_id.in_(ids),  # type: ignore[attr-defined]
    ]
    if org_id is not None:
        where.append(TrailStep.org_id == org_id)
    rows = (
        await db.execute(
            select(TrailStep.activity_id, TrailStep.user_id)
            .join(
                ChapterActivity,
                (ChapterActivity.activity_id == TrailStep.activity_id) & (ChapterActivity.course_id == TrailStep.course_id),
            )
            .join(Activity, Activity.id == TrailStep.activity_id)
            .where(*where)
            .distinct()
        )
    ).all()
    out: dict[int, set[int]] = {}
    for aid, uid in rows:
        out.setdefault(aid, set()).add(uid)
    return out
