"""MKA fork: course campaigns, who owes which course (spec 2026-12-31-mka-course-campaigns-design.md).

The output decides who is emailed, so every step fails closed: only PROVEN ``@mkausa.org`` office accounts
(``course_audience.members``), only published courses that are required and dated, the same audience rules as course
access, and the same sign-off / contact-check treatment as Compliance. Reads only, with a fixed number of queries.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.activities import Activity
from src.db.courses.assignments import Assignment
from src.db.courses.courses import Course
from src.db.mka_campaigns import MkaCourseDue
from src.db.mka_compliance import MkaComplianceCycle, MkaComplianceCycleCourse
from src.db.mka_course_audience import MkaCourseAudience
from src.db.trail_steps import TrailStep
from src.db.users import User
from src.services.mka import automation_templates as tpl
from src.services.mka import compliance, compliance_scope, course_audience
from src.services.mka import trail_counts as tc
from src.services.mka.audience_eval import compile_rule, evaluate_compiled

RECIPIENT_DOMAIN = "@mkausa.org"
OFFICE_ATTRIBUTES = ("department", "level", "role")  # an office account has at least one
PEOPLE_KEYS = ("departments", "levels", "roles")


@dataclass(frozen=True)
class CourseState:
    course_id: int
    title: str
    due_on: date
    status: str  # not_started | in_progress | signoff_needed | finished
    lessons_done: int
    lessons_total: int


@dataclass(frozen=True)
class Person:
    user_id: int
    email: str
    role_title: str
    department: str | None
    signed_in: bool
    courses: tuple[CourseState, ...]

    @property
    def owed(self) -> tuple[CourseState, ...]:
        return tuple(sorted((c for c in self.courses if c.status != "finished"), key=lambda c: (c.due_on, c.title)))


@dataclass(frozen=True)
class _CourseFacts:
    course: Course
    audience: MkaCourseAudience
    due_on: date
    signoff_id: int | None


async def _usable(
    db: AsyncSession, org_id: int, course_ids: list[int], day: date | None = None, *, fresh: bool = False
) -> tuple[dict[int, _CourseFacts], dict[int, int], list[int]]:
    """(usable courses, published lessons per course, activity ids that are not lessons). ``day`` (default: today)
    picks the compliance cycle; ``fresh`` overwrites rows this session already holds."""
    if not course_ids:
        return {}, {}, []
    rows = (
        await db.execute(
            select(Course, MkaCourseAudience, MkaCourseDue.due_on)
            .join(MkaCourseAudience, MkaCourseAudience.course_id == Course.id)  # type: ignore[arg-type]
            .join(MkaCourseDue, MkaCourseDue.course_id == Course.id)  # type: ignore[arg-type]
            .where(
                Course.id.in_(course_ids),  # type: ignore[union-attr]
                Course.org_id == org_id,
                Course.published.is_(True),  # type: ignore[attr-defined]
                MkaCourseAudience.org_id == org_id,
                MkaCourseAudience.mode == "required",
                MkaCourseDue.org_id == org_id,
            )
            .execution_options(populate_existing=fresh)
        )
    ).all()
    if not rows:
        return {}, {}, []
    ids = [course.id for course, _, _ in rows]

    # Sign-off: the cycle Compliance would pick among those carrying the course (none while all are in the future).
    # Lessons: the sign-off and contact-check activities of EVERY cycle are left out.
    carried: dict[int, list[tuple[MkaComplianceCycle, MkaComplianceCycleCourse]]] = {}
    for cycle, link in (
        await db.execute(
            select(MkaComplianceCycle, MkaComplianceCycleCourse)
            .join(MkaComplianceCycleCourse, MkaComplianceCycleCourse.cycle_id == MkaComplianceCycle.id)  # type: ignore[arg-type]
            .where(MkaComplianceCycleCourse.org_id == org_id, MkaComplianceCycleCourse.course_id.in_(ids))  # type: ignore[attr-defined]
            .order_by(MkaComplianceCycle.starts_on.desc(), MkaComplianceCycle.id.desc())  # type: ignore[union-attr, attr-defined]
        )
    ).all():
        carried.setdefault(link.course_id, []).append((cycle, link))
    day = day or date.fromisoformat(compliance.today())
    signoff_of: dict[int, int | None] = {}
    for cid, pairs in carried.items():
        current = compliance_scope.current_cycle([c for c, _ in pairs], day)
        signoff_of[cid] = next((x.signoff_assignment_id for c, x in pairs if current and c.id == current.id), None)

    wanted = [
        a for pairs in carried.values() for _, x in pairs
        for a in (x.signoff_assignment_id, x.contact_check_assignment_id) if a
    ]
    activity_of: dict[int, int] = {}
    if wanted:
        activity_of = dict(
            (
                await db.execute(
                    select(Assignment.id, Assignment.activity_id).where(
                        Assignment.id.in_(wanted), Assignment.org_id == org_id  # type: ignore[union-attr]
                    )
                )
            ).all()
        )
    excluded = sorted(set(activity_of.values()))
    totals = await tc.total_steps_by_course(db, ids, org_id, excluded)

    usable: dict[int, _CourseFacts] = {}
    for course, audience, due_on in rows:
        signoff_id = signoff_of.get(course.id)
        if signoff_id not in activity_of:  # a sign-off that no longer exists cannot be asked for
            signoff_id = None
        if signoff_id or totals.get(course.id, 0) > 0:
            usable[course.id] = _CourseFacts(course, audience, due_on, signoff_id)
    return usable, totals, excluded


async def usable_courses(
    db: AsyncSession, org_id: int, course_ids: list[int], day: date | None = None
) -> dict[int, tuple[Course, MkaCourseAudience, date]]:
    """The courses of ``course_ids`` a campaign can chase: published, required, dated, with a lesson or a sign-off."""
    usable, _, _ = await _usable(db, org_id, course_ids, day)
    return {cid: (f.course, f.audience, f.due_on) for cid, f in usable.items()}


async def unpublished_signoffs(db: AsyncSession, org_id: int, course_ids: list[int]) -> set[int]:
    """The usable courses whose current sign-off activity is unpublished: nobody can finish them."""
    usable, _, _ = await _usable(db, org_id, course_ids)
    signoffs = {f.signoff_id: cid for cid, f in usable.items() if f.signoff_id}
    if not signoffs:
        return set()
    rows = await db.execute(
        select(Assignment.id)
        .join(Activity, Activity.id == Assignment.activity_id)  # type: ignore[arg-type]
        .where(Assignment.id.in_(list(signoffs)), Activity.published.is_(False))  # type: ignore[union-attr, attr-defined]
    )
    return {signoffs[aid] for aid in rows.scalars().all()}


def _people_filter(people: dict) -> tuple | None:
    """The compiled rule for the campaign's people filter (``None`` = no restriction). A key or shape it does not
    understand raises: silently ignoring one would widen the recipients."""
    unknown = sorted(set(people) - set(PEOPLE_KEYS))
    if unknown or not all(people.get(k) is None or isinstance(people[k], list) for k in PEOPLE_KEYS):
        raise ValueError("people takes only the lists " + ", ".join(PEOPLE_KEYS))
    if not any(people.get(k) for k in PEOPLE_KEYS):
        return None
    return compile_rule(course_audience.eval_rule("custom", people))  # type: ignore[arg-type]


def _status(signoff: bool, signed: bool, done: int, total: int) -> str:
    if signed or (not signoff and done >= total):
        return "finished"
    if signoff and done >= total:
        return "signoff_needed"
    return "in_progress" if done else "not_started"


async def load_people(
    db: AsyncSession, org_id: int, course_ids: list[int], people: dict, department: str | None = None, *,
    day: date | None = None, user_id: int | None = None,
) -> list[Person]:
    """Every person the filter and at least one usable course's audience reach, finished courses included.
    ``department`` (a department head's own) is ANDed with ``people`` and cannot be widened by it. ``user_id`` applies
    the same rules to one person, read afresh; ``day`` is the day to judge by (default: today)."""
    wanted = _people_filter(people)
    usable, totals, excluded = await _usable(db, org_id, course_ids, day, fresh=user_id is not None)
    if not usable:
        return []
    compiled: dict[int, tuple[str, tuple | None]] = {}
    for cid, f in usable.items():
        rule = course_audience.eval_rule(f.audience.audience, f.audience.rule)
        compiled[cid] = (f.audience.audience, compile_rule(rule) if rule else None)

    found: list[tuple[int, str, dict, list[int]]] = []
    for uid, _name, email, viewer in await course_audience.members(db, org_id, user_id):
        if viewer is None or not email.strip().lower().endswith(RECIPIENT_DOMAIN):
            continue
        if not any(viewer.get(k) for k in OFFICE_ATTRIBUTES):
            continue
        if department is not None and viewer.get("department") != department:
            continue
        if wanted is not None and not evaluate_compiled(wanted, viewer):
            continue
        cids = [cid for cid, (audience, rule) in compiled.items() if course_audience.matches(audience, rule, viewer)]
        if cids:
            found.append((uid, email, viewer, cids))
    if not found:
        return []

    user_ids = [uid for uid, _, _, _ in found]
    done = {
        (uid, cid): n
        for uid, cid, n, _last in await tc.completed_step_rows(db, list(usable), user_ids, org_id, excluded)
    }
    signoffs = {f.signoff_id: cid for cid, f in usable.items() if f.signoff_id}
    signed = {
        (uid, signoffs[aid])
        for uid, aid, _created in await compliance.signoff_rows(db, org_id, list(signoffs), user_ids)
    }
    signed_in = set(
        (
            await db.execute(
                select(User.id).where(
                    User.id.in_(user_ids),  # type: ignore[union-attr]
                    User.last_login_at.is_not(None)  # type: ignore[union-attr]
                    | User.id.in_(select(TrailStep.user_id).where(TrailStep.user_id.in_(user_ids))),  # type: ignore[union-attr, attr-defined]
                )
            )
        ).scalars().all()
    )

    out: list[Person] = []
    for uid, email, viewer, cids in found:
        states = []
        for cid in cids:
            f = usable[cid]
            total = totals.get(cid, 0)
            n = min(done.get((uid, cid), 0), total)
            states.append(CourseState(
                course_id=cid, title=f.course.name, due_on=f.due_on,
                status=_status(f.signoff_id is not None, (uid, cid) in signed, n, total),
                lessons_done=n, lessons_total=total,
            ))
        out.append(Person(
            user_id=uid,
            email=email,
            # Same office title as the compliance reminders: first title, plus Majlis (else region).
            role_title=tpl.addressee(
                role_title=(viewer.get("role_title") or "").split(" / ")[0],
                majlis=viewer.get("majlis") or viewer.get("region"),
            ),
            department=viewer.get("department"),
            signed_in=uid in signed_in,
            courses=tuple(sorted(states, key=lambda c: (c.due_on, c.title))),
        ))
    return out
