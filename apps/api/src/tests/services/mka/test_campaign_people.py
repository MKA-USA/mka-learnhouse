"""MKA fork: course campaigns, who owes which course (synthetic data on the compliance test world)."""

from datetime import date

import pytest
from sqlalchemy import delete, event

from src.db.courses.courses import Course
from src.db.mka_campaigns import MkaCourseDue
from src.db.mka_compliance import MkaComplianceCycle, MkaComplianceCycleCourse
from src.db.mka_course_audience import MkaCourseAudience
from src.db.users import User
from src.services.mka import campaign_people as cp
from src.services.mka import compliance
from src.tests.routers.mka_compliance_world import (
    add_activity,
    add_assignment,
    add_attributes,
    add_course,
    add_user,
    attest,
    build_world,
    progress,
)

# Course 101: 3 published lessons + 1 unpublished + sign-off 5001. Course 301: 4 plain lessons.
SIGNOFF, PLAIN = 101, 301
LESSONS = [1001, 1002, 1003]
PLAIN_LESSONS = [3001, 3002, 3003, 3004]
DUE = date(2027, 1, 31)
TALEEM = dict(level="national", department="taleem", role="mohtamim", role_title="Mohtamim Taleem")
MAAL = dict(level="local", department="maal", role="nazim_dept", role_title="Nazim Maal", majlis="Albany",
            region="Northeast")


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(compliance, "today", lambda: "2026-11-15")  # inside the world's 2026-27 cycle


async def add_cycle(db, org_id, label, starts, ends, course_id, signoff_id):
    cycle = MkaComplianceCycle(org_id=org_id, label=label, starts_on=starts, deadline_on=ends)
    db.add(cycle)
    await db.commit()
    db.add(MkaComplianceCycleCourse(org_id=org_id, cycle_id=cycle.id, course_id=course_id,
                                    course_uuid=f"course_{course_id}", kind="general", signoff_assignment_id=signoff_id))
    await db.commit()


async def require(db, org_id, course_id, *, due=DUE, mode="required", audience="everyone", rule=None):
    db.add(MkaCourseAudience(course_id=course_id, org_id=org_id, audience=audience, mode=mode, rule=rule))
    if due is not None:
        db.add(MkaCourseDue(course_id=course_id, org_id=org_id, due_on=due))
    await db.commit()


async def person(db, org_id, uid, email=None, **eff):
    email = email or f"p{uid}@mkausa.org"
    await add_user(db, org_id, uid, email)
    await add_attributes(db, uid, email, **(eff or TALEEM))


@pytest.fixture
async def world(db, org, other_org, admin_user, regular_user):
    w = await build_world(db, org, other_org, admin_user, regular_user)
    await add_course(db, org.id, PLAIN, "course_plain", "Cybersecurity", 4, 0, base=3000)
    await require(db, org.id, SIGNOFF)
    await require(db, org.id, PLAIN)
    return w


async def load(db, org, course_ids=(SIGNOFF, PLAIN), people=None, department=None):
    return await cp.load_people(db, org.id, list(course_ids), people or {}, department)


def state(found, uid, course_id):
    (p,) = [p for p in found if p.user_id == uid]
    (c,) = [c for c in p.courses if c.course_id == course_id]
    return c


async def test_signoff_course_is_finished_only_when_signed(db, org, world):
    await person(db, org.id, 60)
    await progress(db, org.id, 60, SIGNOFF, LESSONS, "2026-12-01")
    before = state(await load(db, org), 60, SIGNOFF)
    assert (before.status, before.lessons_done, before.lessons_total) == ("signoff_needed", 3, 3)

    await attest(db, 60, 5001, "2026-12-02")
    after = state(await load(db, org), 60, SIGNOFF)
    assert (after.status, after.lessons_done, after.lessons_total) == ("finished", 3, 3)


async def test_signoff_course_with_some_lessons_is_in_progress(db, org, world):
    await person(db, org.id, 60)
    assert state(await load(db, org), 60, SIGNOFF).status == "not_started"
    await progress(db, org.id, 60, SIGNOFF, LESSONS[:1], "2026-12-01")
    assert state(await load(db, org), 60, SIGNOFF).status == "in_progress"


async def test_signoff_only_course_needs_signoff_until_signed(db, org, world):
    await add_course(db, org.id, 302, "course_attest", "Attest only", 0, 0, base=3100)
    await add_assignment(db, org.id, 302, 3101, 7001)
    db.add(MkaComplianceCycleCourse(org_id=org.id, cycle_id=world.cycle.id, course_id=302, course_uuid="course_attest",
                                    kind="general", signoff_assignment_id=7001))
    await require(db, org.id, 302)
    await person(db, org.id, 60)
    c = state(await load(db, org, [302]), 60, 302)
    assert (c.status, c.lessons_done, c.lessons_total) == ("signoff_needed", 0, 0)
    await attest(db, 60, 7001, "2026-12-02")
    assert state(await load(db, org, [302]), 60, 302).status == "finished"


async def test_current_cycle_wins_over_an_older_one_added_later(db, org, world):
    await add_assignment(db, org.id, SIGNOFF, 1006, 7002)
    # Added later (higher id) but belonging to the older cycle: it must not win.
    await add_cycle(db, org.id, "2025-26", date(2025, 11, 1), date(2025, 12, 1), SIGNOFF, 7002)
    await person(db, org.id, 60)
    await attest(db, 60, 7002, "2025-11-20")
    assert state(await load(db, org), 60, SIGNOFF).status == "not_started"
    await attest(db, 60, 5001, "2026-11-02")
    assert state(await load(db, org), 60, SIGNOFF).status == "finished"


async def test_cycle_containing_today_wins_over_a_later_started_ended_one(db, org, world):
    await add_assignment(db, org.id, SIGNOFF, 1006, 7002)
    await add_cycle(db, org.id, "short", date(2026, 11, 5), date(2026, 11, 10), SIGNOFF, 7002)
    await person(db, org.id, 60)
    await attest(db, 60, 5001, "2026-11-02")
    assert state(await load(db, org), 60, SIGNOFF).status == "finished"


async def test_imported_future_cycle_does_not_reopen_a_signed_course(db, org, world):
    await add_assignment(db, org.id, SIGNOFF, 1006, 7002)
    await add_cycle(db, org.id, "2027-28", date(2027, 11, 1), date(2027, 12, 1), SIGNOFF, 7002)
    await person(db, org.id, 60)
    await progress(db, org.id, 60, SIGNOFF, LESSONS, "2026-11-02")
    await attest(db, 60, 5001, "2026-11-03")
    c = state(await load(db, org), 60, SIGNOFF)
    assert (c.status, c.lessons_done, c.lessons_total) == ("finished", 3, 3)


async def test_only_a_future_cycle_asks_for_no_signoff_and_its_activities_are_not_lessons(db, org, world):
    await add_assignment(db, org.id, PLAIN, 3005, 7003)
    await add_cycle(db, org.id, "2027-28", date(2027, 11, 1), date(2027, 12, 1), PLAIN, 7003)
    await person(db, org.id, 60)
    await progress(db, org.id, 60, PLAIN, PLAIN_LESSONS, "2026-11-02")
    c = state(await load(db, org), 60, PLAIN)
    assert (c.status, c.lessons_done, c.lessons_total) == ("finished", 4, 4)


async def test_old_cycle_signoff_activity_is_not_a_lesson_of_a_reused_course(db, org, world):
    await add_assignment(db, org.id, SIGNOFF, 1006, 7002)  # still published
    await add_cycle(db, org.id, "2025-26", date(2025, 11, 1), date(2025, 12, 1), SIGNOFF, 7002)
    await person(db, org.id, 60)
    await progress(db, org.id, 60, SIGNOFF, LESSONS, "2026-11-02")
    c = state(await load(db, org), 60, SIGNOFF)
    assert (c.status, c.lessons_done, c.lessons_total) == ("signoff_needed", 3, 3)


async def test_contact_check_activity_is_not_a_lesson(db, org, world):
    await require(db, org.id, 102)  # sign-off 5002 (activity 1015), contact check 5003 (activity 1016)
    await person(db, org.id, 60)
    await progress(db, org.id, 60, 102, [1011, 1012], "2026-11-02")
    c = state(await load(db, org, [102]), 60, 102)
    assert (c.status, c.lessons_done, c.lessons_total) == ("signoff_needed", 2, 2)


async def test_plain_course_finishes_on_last_lesson(db, org, world):
    await person(db, org.id, 60)
    await person(db, org.id, 61)
    await progress(db, org.id, 60, PLAIN, PLAIN_LESSONS[:2], "2026-12-01")
    await progress(db, org.id, 61, PLAIN, PLAIN_LESSONS, "2026-12-01")
    found = await load(db, org)
    half, full = state(found, 60, PLAIN), state(found, 61, PLAIN)
    assert (half.status, half.lessons_done, half.lessons_total, half.title, half.due_on) == (
        "in_progress", 2, 4, "Cybersecurity", DUE)
    assert (full.status, full.lessons_done, full.lessons_total) == ("finished", 4, 4)


async def test_finished_people_are_returned_and_owed_is_sorted(db, org, world):
    await add_course(db, org.id, 303, "course_early", "Zed early", 1, 0, base=3200)
    await add_course(db, org.id, 304, "course_alpha", "Alpha", 1, 0, base=3300)
    await require(db, org.id, 303, due=date(2027, 1, 5))
    await require(db, org.id, 304)
    await person(db, org.id, 60)
    await progress(db, org.id, 60, PLAIN, PLAIN_LESSONS, "2026-12-01")
    (p,) = await load(db, org, [SIGNOFF, PLAIN, 303, 304])
    assert [c.course_id for c in p.owed] == [303, 304, SIGNOFF]  # due date, then title

    await progress(db, org.id, 60, 304, [3301], "2026-12-01")
    (done,) = await load(db, org, [304])
    assert done.courses[0].status == "finished" and done.owed == ()


async def test_course_dropped_when_unpublished_optin_or_undated(db, org, world):
    await add_course(db, org.id, 305, "course_x", "X", 1, 0, base=3400)
    await require(db, org.id, 305, audience="custom", rule={"departments": ["maal"], "levels": [], "roles": []})
    await person(db, org.id, 60, **MAAL)  # only one who gets course 305
    await person(db, org.id, 61)

    async def assert_dropped():
        assert 305 not in await cp.usable_courses(db, org.id, [305, PLAIN])
        assert await load(db, org, [305]) == []
        assert {p.user_id for p in await load(db, org, [305, PLAIN])} == {60, 61}
        assert [c.course_id for c in (await load(db, org, [305, PLAIN]))[0].courses] == [PLAIN]

    assert [p.user_id for p in await load(db, org, [305])] == [60]

    course = await db.get(Course, 305)
    course.published = False
    await db.commit()
    await assert_dropped()
    course.published = True
    aud = await db.get(MkaCourseAudience, 305)
    aud.mode = "optin"
    await db.commit()
    await assert_dropped()
    aud.mode = "required"
    await db.execute(delete(MkaCourseDue).where(MkaCourseDue.course_id == 305))
    await db.commit()
    await assert_dropped()


async def test_usable_courses_returns_course_audience_and_due(db, org, world):
    await add_course(db, org.id, 306, "course_empty", "No lessons", 0, 1, base=3500)
    await require(db, org.id, 306)
    usable = await cp.usable_courses(db, org.id, [PLAIN, SIGNOFF, 306, 999, 201])
    assert set(usable) == {PLAIN, SIGNOFF}  # no published lesson and no sign-off; unknown; other org
    course, audience, due = usable[PLAIN]
    assert (course.name, audience.mode, due) == ("Cybersecurity", "required", DUE)
    assert await cp.usable_courses(db, org.id, []) == {}


async def test_existing_account_is_not_signed_in(db, org, world):
    for uid in (60, 61, 62):
        await person(db, org.id, uid)
    user = await db.get(User, 61)
    user.last_login_at = "2026-12-01 10:00:00"
    await db.commit()
    await add_course(db, org.id, 307, "course_other", "Not in campaign", 1, 0, base=3600)
    await progress(db, org.id, 62, 307, [3601], "2026-12-01")
    assert {p.user_id: p.signed_in for p in await load(db, org)} == {60: False, 61: True, 62: True}


async def test_person_fields(db, org, world):
    await person(db, org.id, 60, **MAAL)
    (p,) = await load(db, org)
    assert (p.email, p.role_title, p.department) == ("p60@mkausa.org", "Nazim Maal, Albany", "maal")


async def test_people_filter_keys_combine_with_and(db, org, world):
    await person(db, org.id, 60)
    await person(db, org.id, 61, **MAAL)

    async def ids(people):
        return [p.user_id for p in await load(db, org, people=people)]

    assert await ids({}) == [60, 61]
    assert await ids({"departments": [], "levels": [], "roles": []}) == [60, 61]
    assert await ids({"departments": ["maal"]}) == [61]
    assert await ids({"departments": ["maal", "taleem"], "levels": ["national"]}) == [60]
    assert await ids({"roles": ["nazim_dept"], "levels": ["national"]}) == []


@pytest.mark.parametrize("people", [
    {"department": ["maal"]},
    {"departments": "maal"},
    {"departments": ""},
    {"levels": False},
    {"roles": 0},
    {"departments": {}},
])
async def test_malformed_people_filter_is_refused_not_widened(db, org, world, people):
    await person(db, org.id, 60)
    with pytest.raises(ValueError):
        await load(db, org, people=people)


async def test_none_in_the_people_filter_means_no_restriction(db, org, world):
    await person(db, org.id, 60)
    assert [p.user_id for p in await load(db, org, people={"departments": None, "roles": None})] == [60]


async def test_only_office_accounts_are_returned(db, org, world):
    await add_user(db, org.id, 60, "personal@mkausa.org")  # proven address, no office attribute
    await add_attributes(db, 60, "personal@mkausa.org")
    await person(db, org.id, 61, level="local")
    await person(db, org.id, 62, department="maal")
    await person(db, org.id, 63, role="sadr")
    assert [p.user_id for p in await load(db, org)] == [61, 62, 63]


async def test_department_cannot_be_widened(db, org, world):
    await person(db, org.id, 60)
    await person(db, org.id, 61, **MAAL)
    assert await load(db, org, people={"departments": ["taleem"]}, department="maal") == []
    assert [p.user_id for p in await load(db, org, department="maal")] == [61]
    assert await load(db, org, department="") == []


async def test_outside_or_unproven_address_excluded(db, org, other_org, world):
    await person(db, org.id, 60)
    await person(db, org.id, 61, "someone@gmail.com")
    await person(db, org.id, 62, "someone@notmkausa.org")
    await add_user(db, org.id, 63, "noproof@mkausa.org")  # no attributes row
    await add_user(db, org.id, 64, "stale@mkausa.org")
    await add_attributes(db, 64, "stale@mkausa.org", stale=True, **TALEEM)
    await add_user(db, org.id, 65, "renamed@mkausa.org")
    await add_attributes(db, 65, "renamed@mkausa.org", email_seen="old@mkausa.org", **TALEEM)
    await person(db, other_org.id, 66)  # not a member of this org
    await person(db, org.id, 67, "Upper@MKAUSA.ORG")
    assert [p.user_id for p in await load(db, org)] == [60, 67]


async def test_query_count_is_constant(db, org, world):
    async def add(uids):
        for uid in uids:
            await person(db, org.id, uid)
            await progress(db, org.id, uid, SIGNOFF, LESSONS[:1], "2026-12-01")
            await attest(db, uid, 5001, "2026-12-02")

    async def count():
        statements = []

        def spy(conn, cursor, statement, *args):
            statements.append(statement)

        engine = db.bind.sync_engine
        event.listen(engine, "before_cursor_execute", spy)
        try:
            found = await load(db, org)
        finally:
            event.remove(engine, "before_cursor_execute", spy)
        return len(found), len(statements)

    await add(range(100, 105))
    n5, q5 = await count()
    await add(range(105, 150))
    n50, q50 = await count()
    assert (n5, n50) == (5, 50)
    assert q5 == q50 > 0


async def test_unpublished_lesson_is_not_counted(db, org, world):
    await add_activity(db, org.id, PLAIN, 3005, published=False)
    await person(db, org.id, 60)
    assert state(await load(db, org), 60, PLAIN).lessons_total == 4
