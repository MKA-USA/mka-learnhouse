"""MKA fork: member-wide course reports (member roster, Task 7). Synthetic data only."""

import pytest
from fastapi import HTTPException
from sqlalchemy import event, insert

from src.db.courses.courses import Course
from src.db.mka_member import MkaMember, MkaMemberCourse
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.services.mka.compliance_scope import Scope
from src.services.mka.member_reports import member_report, resolve_report_course
from src.services.mka.trail_counts import count_completed_steps, total_steps
from src.tests.routers.mka_compliance_world import NOW, add_course, add_user, progress

ALL = lambda org: Scope("all", org.id, "admin_role", 1)  # noqa: E731
FILTERED = lambda org, field, value: Scope("filtered", org.id, "attribute_filter", 7, filter_field=field, filter_value=value)  # noqa: E731


def member_values(org_id, n, *, majlis="Dallas", region="Gulf", active=True, user_id=None, first="F", last=None):
    return dict(
        org_id=org_id, sf_contact_id=f"003{n:015d}", first_name=first, last_name=last or f"L{n}", majlis=majlis,
        region=region, tanzeem="khuddam", sf_status="Active", active=active, user_id=user_id, claim_epoch=0,
        created_at=__import__("datetime").datetime(2026, 1, 1), updated_at=__import__("datetime").datetime(2026, 1, 1),
    )


async def add_members(db, rows):
    await db.execute(insert(MkaMember), rows)
    await db.commit()


async def member_wide(db, org, cid=1, department=None, n_lessons=3):
    await add_course(db, org.id, cid, f"course_mw{cid}", f"Course {cid}", n_lessons, base=cid * 100)
    db.add(MkaMemberCourse(org_id=org.id, course_id=cid, department=department))
    await db.commit()
    return await db.get(Course, cid)


async def world(db, org):
    """Majlis Dallas (Gulf): one inactive, one unclaimed, three linked at 0 / 1 / all lessons. Houston (Gulf): 1 unclaimed.
    Boston (Northeast): 1 linked, in progress."""
    course = await member_wide(db, org)
    for uid in (11, 12, 13, 14):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await add_members(db, [
        member_values(org.id, 1, active=False),                      # inactive: outside the denominator
        member_values(org.id, 2),                                    # unclaimed
        member_values(org.id, 3, user_id=11),                        # linked, nothing done
        member_values(org.id, 4, user_id=12),                        # linked, 1 of 3
        member_values(org.id, 5, user_id=13),                        # linked, 3 of 3
        member_values(org.id, 6, majlis="Houston"),                  # unclaimed
        member_values(org.id, 7, majlis="Boston", region="Northeast", user_id=14),  # linked, 2 of 3
    ])
    await progress(db, org.id, 12, 1, [101], "2026-12-01")
    await progress(db, org.id, 13, 1, [101, 102, 103], "2026-12-02")
    await progress(db, org.id, 14, 1, [101, 102], "2026-12-03")
    return course


async def test_report_denominator_active_only(db, org):
    course = await world(db, org)
    report = await member_report(db, ALL(org), course)
    assert report["rollup"]["overall"]["total"] == 6  # the inactive row is not counted


async def test_report_states(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "region", "gulf"), course)  # case-insensitive match
    states = {r["last_name"]: r["state"] for r in report["rows"]}
    assert states == {"L2": "not_claimed", "L3": "not_started", "L4": "in_progress", "L5": "completed", "L6": "not_claimed"}
    overall = report["rollup"]["overall"]
    assert (overall["not_claimed"], overall["not_started"], overall["in_progress"], overall["completed"]) == (2, 1, 1, 1)
    assert overall["claim_rate"] == 0.6  # 3 of 5 linked


async def test_report_unpublished_lessons_and_other_courses_do_not_count(db, org):
    course = await member_wide(db, org, n_lessons=2)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await add_members(db, [member_values(org.id, 1, user_id=11)])
    await progress(db, org.id, 11, 1, [101, 102], "2026-12-01")
    other = await member_wide(db, org, cid=2, n_lessons=5)
    await progress(db, org.id, 11, 2, [201], "2026-12-01")
    report = await member_report(db, ALL(org), course)
    assert report["rollup"]["overall"]["completed"] == 1
    assert (await member_report(db, ALL(org), other))["rollup"]["overall"]["in_progress"] == 1
    assert await total_steps(db, 1) == 2 and await count_completed_steps(db, 1, [11, 99]) == {11: 2}
    assert await count_completed_steps(db, 1, []) == {}


async def test_report_majlis_scope_rows(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "majlis", " dallas "), course)
    assert {r["last_name"] for r in report["rows"]} == {"L2", "L3", "L4", "L5"}  # Houston / Boston / inactive left out
    assert report["rollup"]["overall"]["total"] == 4
    assert [m["majlis"] for m in report["rollup"]["by_majlis"]] == ["Dallas"]
    assert {"member_id", "first_name", "state", "lessons_done", "lessons_total"} <= set(report["rows"][0])


async def test_report_region_scope_rows_limited_to_region(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "region", "Northeast"), course)
    assert [r["last_name"] for r in report["rows"]] == ["L7"] and report["rows"][0]["lessons_done"] == 2


async def test_report_empty_filter_fails_closed(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "majlis", "  "), course)
    assert report["rows"] == [] and report["rollup"]["overall"]["total"] == 0 and report["rollup"]["overall"]["claim_rate"] == 0.0


async def test_report_national_rollup_has_no_names(db, org):
    course = await world(db, org)
    report = await member_report(db, ALL(org), course)
    assert "rows" not in report
    text = repr(report)
    assert "L2" not in text and "first_name" not in text
    assert {m["majlis"] for m in report["rollup"]["by_majlis"]} == {"Dallas", "Houston", "Boston"}
    assert {r["region"]: r["total"] for r in report["rollup"]["by_region"]} == {"Gulf": 5, "Northeast": 1}


async def test_report_department_scope_limited_to_dept_course(db, org):
    tabligh = await member_wide(db, org, cid=1, department="tabligh")
    await member_wide(db, org, cid=2, department="maal")
    await member_wide(db, org, cid=3, department=None)
    await add_members(db, [member_values(org.id, 1), member_values(org.id, 2, majlis="Boston", region="Northeast")])
    scope = FILTERED(org, "department", "Tabligh")
    link, course = await resolve_report_course(db, scope, "course_mw1")
    assert link.department == "tabligh"
    for other in ("course_mw2", "course_mw3"):  # another department's and a general course
        with pytest.raises(HTTPException) as exc:
            await resolve_report_course(db, scope, other)
        assert exc.value.status_code == 403
    report = await member_report(db, scope, tabligh)  # all active members, no names
    assert report["rollup"]["overall"]["total"] == 2 and "rows" not in report


async def test_report_non_member_wide_course_404(db, org, other_org):
    await add_course(db, org.id, 1, "course_plain", "Plain", 2)
    await member_wide(db, org, cid=2)
    await add_course(db, other_org.id, 3, "course_elsewhere", "Elsewhere", 2, base=300)
    db.add(MkaMemberCourse(org_id=other_org.id, course_id=3, department=None))
    await db.commit()
    for uuid in ("course_plain", "course_nope", "course_elsewhere"):
        with pytest.raises(HTTPException) as exc:
            await resolve_report_course(db, ALL(org), uuid)
        assert exc.value.status_code == 404
    assert (await resolve_report_course(db, ALL(org), "mw2"))[1].id == 2  # the bare uuid works too (stored as course_mw2)? no


async def test_report_other_scopes_403(db, org):
    await member_wide(db, org)
    for kind in ("own", "none"):
        with pytest.raises(HTTPException) as exc:
            await resolve_report_course(db, Scope(kind, org.id, "author", 7), "course_mw1")
        assert exc.value.status_code == 403


async def test_report_query_count_4500(db, org, engine):
    course = await member_wide(db, org, n_lessons=3)
    n_linked = 3000
    users = list(range(1000, 1000 + n_linked))
    members = [
        member_values(org.id, i, majlis=f"M{i % 50}", region=f"R{i % 5}", user_id=users[i] if i < n_linked else None)
        for i in range(4500)
    ]
    for i in range(0, len(members), 1000):
        await add_members(db, members[i:i + 1000])
    await db.execute(insert(Trail), [dict(id=u, user_id=u, org_id=org.id, trail_uuid=f"trail_{u}", creation_date=NOW, update_date=NOW) for u in users])
    await db.execute(insert(TrailRun), [
        dict(id=u, trail_id=u, course_id=1, org_id=org.id, user_id=u, status=StatusEnum.STATUS_IN_PROGRESS, creation_date=NOW, update_date=NOW)
        for u in users
    ])
    steps = [
        dict(complete=True, teacher_verified=False, grade="", data={}, trailrun_id=u, trail_id=u, activity_id=101 + k, course_id=1,
             org_id=org.id, user_id=u, creation_date="2026-12-01 10:00:00.000000", update_date="2026-12-01 10:00:00.000000")
        for u in users for k in range(u % 4) if k < 3  # 0..3 lessons per linked member
    ]
    for i in range(0, len(steps), 2000):
        await db.execute(insert(TrailStep), steps[i:i + 2000])
    await db.commit()

    statements: list[str] = []
    sync_engine = engine.sync_engine
    listener = lambda conn, cursor, statement, params, context, executemany: statements.append(statement)  # noqa: E731
    event.listen(sync_engine, "before_cursor_execute", listener)
    try:
        report = await member_report(db, ALL(org), course)
    finally:
        event.remove(sync_engine, "before_cursor_execute", listener)

    assert len(statements) <= 6, statements
    overall = report["rollup"]["overall"]
    assert overall["total"] == 4500 and overall["not_claimed"] == 1500
    assert overall["claim_rate"] == round(3000 / 4500, 4)
    assert overall["completed"] == sum(1 for u in users if u % 4 >= 3)
    assert "rows" not in report
