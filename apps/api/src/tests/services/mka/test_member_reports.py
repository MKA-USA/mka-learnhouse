"""MKA fork: member-wide course reports (member roster, Tasks 7 and 9). Synthetic data only."""

import json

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
from src.services.mka.trail_counts import completed_by_activity, count_completed_steps, course_activities, total_steps
from src.tests.routers.mka_compliance_world import NOW, add_course, add_user, progress

ALL = lambda org: Scope("all", org.id, "admin_role", 1)  # noqa: E731
FILTERED = lambda org, field, value: Scope("filtered", org.id, "attribute_filter", 7, filter_field=field, filter_value=value)  # noqa: E731


def member_values(org_id, n, *, majlis="Dallas", region="Gulf", active=True, user_id=None, first=None, last=None, link_status=None):
    return dict(
        org_id=org_id, sf_contact_id=f"003{n:015d}", first_name=first or f"F{n}", last_name=last or f"L{n}", amc_id=f"AMC{n:04d}", sf_email=f"m{n}@example.invalid", majlis=majlis,
        region=region, tanzeem="khuddam", sf_status="Active", active=active, user_id=user_id, claim_epoch=0, link_status=link_status,
        created_at=__import__("datetime").datetime(2026, 1, 1), updated_at=__import__("datetime").datetime(2026, 1, 1),
    )


async def add_members(db, rows):
    await db.execute(insert(MkaMember), rows)
    await db.commit()


async def member_wide(db, org, cid=1, department=None, n_lessons=3, n_unpublished=0):
    await add_course(db, org.id, cid, f"course_mw{cid}", f"Course {cid}", n_lessons, n_unpublished=n_unpublished, base=cid * 100)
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
    states = {r["amc_id"]: r["state"] for r in report["rows"]}
    assert states == {
        "AMC0002": "not_claimed", "AMC0003": "not_started", "AMC0004": "in_progress", "AMC0005": "completed", "AMC0006": "not_claimed",
    }
    overall = report["rollup"]["overall"]
    assert (overall["not_claimed"], overall["not_started"], overall["in_progress"], overall["completed"]) == (2, 1, 1, 1)
    assert overall["claim_rate"] == 0.6  # 3 of 5 linked


async def test_report_unpublished_lessons_and_other_courses_do_not_count(db, org):
    course = await member_wide(db, org, n_lessons=2, n_unpublished=2)  # published 101, 102; unpublished 103, 104
    await add_user(db, org.id, 11, "u11@example.invalid")
    await add_members(db, [member_values(org.id, 1, user_id=11)])
    await progress(db, org.id, 11, 1, [101, 102, 103], "2026-12-01")  # 103 is unpublished: must not count
    other = await member_wide(db, org, cid=2, n_lessons=5)
    await progress(db, org.id, 11, 2, [201], "2026-12-01")
    report = await member_report(db, ALL(org), course)
    assert report["rollup"]["overall"]["completed"] == 1 and report["course"]["lessons_total"] == 2
    assert (await member_report(db, ALL(org), other))["rollup"]["overall"]["in_progress"] == 1
    assert await total_steps(db, 1) == 2 and await count_completed_steps(db, 1, [11, 99]) == {11: 2}
    assert await total_steps(db, 1, org.id) == 2 and await count_completed_steps(db, 1, [11], org.id) == {11: 2}
    assert await count_completed_steps(db, 1, []) == {}


async def test_lessons_breakdown_counts_and_rate_against_full_roster(db, org):
    course = await world(db, org)  # 6 active members: 4 linked (users 11-14), 2 unclaimed; inactive row left out
    report = await member_report(db, ALL(org), course)
    first, second, third = report["lessons"]
    # 101: users 12, 13, 14 completed it; 102: 13, 14; 103: 13. The unclaimed members count in the denominator only.
    assert [(x["completed"], x["completion_rate"]) for x in (first, second, third)] == [(3, 0.5), (2, 0.3333), (1, 0.1667)]
    assert first["by_region"] == {"Gulf": 2, "Northeast": 1}
    assert first["by_majlis"] == {"Dallas": 2, "Houston": 0, "Boston": 1}
    assert set(first) == {"activity_uuid", "name", "chapter", "completed", "completion_rate", "by_region", "by_majlis"}
    assert (first["activity_uuid"], first["name"], first["chapter"]) == ("activity_101", "act101", "Ch")


async def test_lessons_in_course_order_published_only(db, org):
    course = await member_wide(db, org, n_lessons=2, n_unpublished=1)  # 101, 102 published; 103 unpublished
    await add_user(db, org.id, 11, "u11@example.invalid")
    await add_members(db, [member_values(org.id, 1, user_id=11)])
    await progress(db, org.id, 11, 1, [102, 103], "2026-12-01")  # one published and one unpublished lesson completed
    lessons = (await member_report(db, ALL(org), course))["lessons"]
    assert [x["name"] for x in lessons] == ["act101", "act102"]
    assert [x["completed"] for x in lessons] == [0, 1]
    assert [a["order"] for a in await course_activities(db, 1, org.id)] == [0, 1]
    assert await completed_by_activity(db, 1, [11, 99], org.id) == {102: {11}}  # the unpublished lesson is not counted
    assert await completed_by_activity(db, 1, []) == {}


def keys(report):
    return {frozenset(r) - {"member_id", "state", "steps_done", "steps_total", "majlis", "region"} for r in report["rows"]}


async def test_provisional_links_count_as_claimed_and_are_counted_unconfirmed(db, org):
    course = await member_wide(db, org)
    for uid in (11, 12, 13):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await add_members(db, [
        member_values(org.id, 2),                                          # unclaimed
        member_values(org.id, 3, user_id=11, link_status="confirmed"),
        member_values(org.id, 4, user_id=12, link_status="provisional"),   # temporary link: a linked member
        member_values(org.id, 5, user_id=13, link_status="provisional", majlis="Houston"),
    ])
    await progress(db, org.id, 12, 1, [101], "2026-12-01")
    report = await member_report(db, ALL(org), course)
    overall = report["rollup"]["overall"]
    assert (overall["total"], overall["claimed"], overall["unconfirmed"], overall["not_claimed"]) == (4, 3, 2, 1)
    assert overall["claim_rate"] == 0.75
    assert overall["in_progress"] == 1  # the provisional link's progress counts like any linked member's
    by_majlis = {r["majlis"]: r for r in report["rollup"]["by_majlis"]}
    assert (by_majlis["Dallas"]["claimed"], by_majlis["Dallas"]["unconfirmed"]) == (2, 1)
    assert (by_majlis["Houston"]["claimed"], by_majlis["Houston"]["unconfirmed"]) == (1, 1)
    assert [r["unconfirmed"] for r in report["rollup"]["by_region"]] == [2]


async def test_majlis_rows_carry_confirmed_other_tiers_do_not(db, org):
    course = await member_wide(db, org)
    for uid in (11, 12):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await add_members(db, [
        member_values(org.id, 2),
        member_values(org.id, 3, user_id=11, link_status="confirmed"),
        member_values(org.id, 4, user_id=12, link_status="provisional"),
    ])
    majlis = await member_report(db, FILTERED(org, "majlis", "Dallas"), course)
    assert {r["amc_id"]: (r["claimed"], r["confirmed"]) for r in majlis["rows"]} == {
        "AMC0002": (False, False), "AMC0003": (True, True), "AMC0004": (True, False),
    }
    for scope in (FILTERED(org, "region", "Gulf"), ALL(org)):
        report = await member_report(db, scope, course)
        assert all({"confirmed", "claimed"}.isdisjoint(r) for r in report["rows"])
        assert report["rollup"]["overall"]["unconfirmed"] == 1 and report["rollup"]["overall"]["claimed"] == 2


async def test_rows_identity_tier_majlis_full(db, org):
    report = await member_report(db, FILTERED(org, "majlis", "Dallas"), await world(db, org))
    assert keys(report) == {frozenset({"first_name", "last_name", "amc_id", "email", "claimed", "confirmed"})}
    by_amc = {r["amc_id"]: r for r in report["rows"]}
    assert by_amc["AMC0002"]["claimed"] is False and by_amc["AMC0003"]["claimed"] is True
    assert by_amc["AMC0003"]["email"] == "m3@example.invalid" and by_amc["AMC0003"]["last_name"] == "L3"
    assert "user_id" not in repr(report) and "sf_contact_id" not in repr(report)


async def test_rows_identity_tier_region_partial(db, org):
    report = await member_report(db, FILTERED(org, "region", "Gulf"), await world(db, org))
    assert keys(report) == {frozenset({"first_name", "last_initial", "amc_id"})}
    assert {r["last_initial"] for r in report["rows"]} == {"L."}
    text = repr(report)
    assert "last_name" not in text and "email" not in text and "example.invalid" not in text and "L2" not in text


async def test_rows_identity_tier_national_first_name_amc_only(db, org):
    report = await member_report(db, ALL(org), await world(db, org))
    assert len(report["rows"]) == 6 and keys(report) == {frozenset({"first_name", "amc_id"})}
    text = repr(report)
    assert "last_name" not in text and "email" not in text and "example.invalid" not in text and "L2" not in text


async def test_rows_identity_tier_department_first_name_amc_only(db, org):
    course = await member_wide(db, org, cid=1, department="tabligh")
    await add_members(db, [member_values(org.id, 1), member_values(org.id, 2, majlis="Boston", region="Northeast")])
    report = await member_report(db, FILTERED(org, "department", "tabligh"), course)
    assert len(report["rows"]) == 2 and keys(report) == {frozenset({"first_name", "amc_id"})}
    assert "last_name" not in repr(report) and "example.invalid" not in repr(report)


async def test_lesson_by_majlis_limited_to_scope(db, org):
    report = await member_report(db, FILTERED(org, "region", "Gulf"), await world(db, org))
    for lesson in report["lessons"]:
        assert set(lesson["by_region"]) == {"Gulf"} and set(lesson["by_majlis"]) == {"Dallas", "Houston"}
    assert report["lessons"][0]["completed"] == 2 and report["lessons"][0]["completion_rate"] == 0.4  # 2 of the 5 Gulf members


async def test_report_majlis_scope_rows(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "majlis", " dallas "), course)
    assert {r["amc_id"] for r in report["rows"]} == {"AMC0002", "AMC0003", "AMC0004", "AMC0005"}  # Houston / Boston / inactive left out
    assert report["rollup"]["overall"]["total"] == 4
    assert [m["majlis"] for m in report["rollup"]["by_majlis"]] == ["Dallas"]
    assert {"member_id", "first_name", "state", "steps_done", "steps_total"} <= set(report["rows"][0])


async def test_report_region_scope_rows_limited_to_region(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "region", "Northeast"), course)
    assert [r["amc_id"] for r in report["rows"]] == ["AMC0007"] and report["rows"][0]["steps_done"] == 2


async def test_report_empty_filter_fails_closed(db, org):
    course = await world(db, org)
    report = await member_report(db, FILTERED(org, "majlis", "  "), course)
    assert report["rows"] == [] and report["lessons"][0]["completed"] == 0 and report["lessons"][0]["completion_rate"] == 0.0
    assert report["rollup"]["overall"]["total"] == 0 and report["rollup"]["overall"]["claim_rate"] == 0.0


async def test_report_national_rollup_by_majlis_and_region(db, org):
    report = await member_report(db, ALL(org), await world(db, org))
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
    report = await member_report(db, scope, tabligh)  # all active members
    assert report["rollup"]["overall"]["total"] == 2 and len(report["rows"]) == 2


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
    assert (await resolve_report_course(db, ALL(org), "mw2"))[1].id == 2  # the bare uuid resolves too (stored as course_mw2)


async def test_report_token_scope_gets_rollups_only(db, org):
    """A token passes the explicit rollups-only branch (not the national tier); an admin still gets rows."""
    course = await world(db, org)
    token = Scope("all", org.id, "token")
    report = await member_report(db, token, course)
    assert "rows" not in report and report["rollup"]["overall"]["total"] == 6 and report["lessons"]
    dumped = json.dumps(report)
    for needle in ("F2", "F3", "AMC000", "example.invalid", "L3", "003000"):
        assert needle not in dumped
    assert "rows" in await member_report(db, ALL(org), course)
    # the loosening is token-only: other 'all' sources outside the national tier stay refused
    with pytest.raises(HTTPException) as exc:
        await member_report(db, Scope("all", org.id, "org_update_right"), course)
    assert exc.value.status_code == 403


async def test_course_activities_keeps_lessons_whose_chapter_row_is_missing(db, org):
    from sqlalchemy import delete
    from src.db.courses.chapters import Chapter

    await member_wide(db, org, n_lessons=2)
    await db.execute(delete(Chapter))
    await db.commit()
    acts = await course_activities(db, 1, org.id)
    assert [a["name"] for a in acts] == ["act101", "act102"] and all(a["chapter_name"] is None for a in acts)


async def test_report_other_scopes_403(db, org):
    await member_wide(db, org)
    for kind in ("own", "none"):
        with pytest.raises(HTTPException) as exc:
            await resolve_report_course(db, Scope(kind, org.id, "author", 7), "course_mw1")
        assert exc.value.status_code == 403


async def test_report_query_count_4500_30_lessons(db, org, engine):
    course = await member_wide(db, org, n_lessons=30)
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
        for u in users for k in range(u % 31)  # 0..30 lessons per linked member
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

    assert len(statements) == 5, statements  # members, lesson total, step counts, lesson list, completions per lesson
    overall = report["rollup"]["overall"]
    assert overall["total"] == 4500 and overall["not_claimed"] == 1500
    assert overall["claim_rate"] == round(3000 / 4500, 4)
    assert overall["completed"] == sum(1 for u in users if u % 31 == 30)
    assert len(report["rows"]) == 4500 and len(report["lessons"]) == 30
    assert report["lessons"][0]["completed"] == sum(1 for u in users if u % 31 >= 1)
