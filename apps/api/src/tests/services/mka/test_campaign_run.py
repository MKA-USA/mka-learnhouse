"""MKA fork: the daily campaign run (synthetic data on the compliance test world; the transport is always a stub)."""

import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.courses.courses import Course
from src.db.mka_automation import MkaAutomationSendLog
from src.db.mka_campaigns import MkaCampaign, MkaCampaignCoverage, MkaCourseDue
from src.db.mka_course_audience import MkaCourseAudience
from src.db.users import User
from src.services.mka import automation_reminders as rem
from src.services.mka import automation_send as send
from src.services.mka import campaign_people as cp
from src.services.mka import campaign_run as run
from src.services.mka import campaigns as svc
from src.services.mka import compliance
from src.tests.routers.mka_compliance_world import (
    add_attributes,
    add_course,
    add_user,
    attest,
    build_world,
    progress,
)

D = date
SIGNOFF, CYBER, FOUNDATION, THIRD = 101, 301, 302, 303  # 101 has 3 lessons and sign-off 5001; the others 2 lessons
LESSONS = {SIGNOFF: [1001, 1002, 1003], CYBER: [3001, 3002], FOUNDATION: [3101, 3102], THIRD: [3201, 3202]}
LAUNCH, DUE = D(2027, 1, 12), D(2027, 1, 31)  # a ramp from Tue Jan 12: 12 15 19 21 23 25 27 28 29 30 31
TESTER = "tester@mkausa.org"
LEADERS = ["lead1@mkausa.org", "lead2@mkausa.org"]


def at(month, day, hour=15):
    return datetime(2027, month, day, hour, tzinfo=timezone.utc)


class Transport:
    def __init__(self):
        self.calls = []
        self.fail_for = set()
        self.before = None

    def __call__(self, **kw):
        if self.before:
            self.before(kw)
        if kw["to"] in self.fail_for:
            raise RuntimeError("smtp down")
        self.calls.append(kw)

    @property
    def to(self):
        return [c["to"] for c in self.calls]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("MKA_AUTOMATION_TEST_RECIPIENT", "MKA_COMPLIANCE_TZ", "MKA_AUTOMATION_RUN_SEND_CAP",
                 "MKA_REMINDER_MAX_ADDRESS_FAILURES", "MKA_AUTOMATION_MAX_CONSECUTIVE_FAILURES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MKA_AUTOMATION_ENABLED", "1")
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "1")
    monkeypatch.setenv("MKA_AUTOMATION_SEND_DELAY_SECONDS", "0")
    monkeypatch.setenv("LEARNHOUSE_PLATFORM_URL", "https://ilm.example.test")

    def clock():
        raise AssertionError("the run must take its day from now, not from the clock")

    monkeypatch.setattr(compliance, "today", clock)


@pytest.fixture
def transport(monkeypatch):
    t = Transport()
    monkeypatch.setattr(send.email_pipeline, "deliver_message", t)
    return t


async def require(db, org_id, course_id, due=DUE):
    db.add(MkaCourseAudience(course_id=course_id, org_id=org_id, audience="everyone", mode="required"))
    db.add(MkaCourseDue(course_id=course_id, org_id=org_id, due_on=due))
    await db.commit()


async def people(db, org_id, *uids, department="taleem"):
    for uid in uids:
        email = f"p{uid}@mkausa.org"
        await add_user(db, org_id, uid, email)
        await add_attributes(db, uid, email, level="national", department=department, role="mohtamim",
                             role_title=f"Office {uid}")


@pytest.fixture
async def world(db, org, other_org, admin_user, regular_user):
    w = await build_world(db, org, other_org, admin_user, regular_user)
    for cid, base in ((CYBER, 3000), (FOUNDATION, 3100), (THIRD, 3200)):
        await add_course(db, org.id, cid, f"course_c{cid}", f"Course {cid}", 2, 0, base=base)
        await require(db, org.id, cid)
    return w


async def campaign(db, org_id, course_ids=(CYBER,), **kw):
    values = dict(
        campaign_uuid=f"campaign_{datetime.now().timestamp()}", org_id=org_id, name="January", subject="Please finish",
        intro="Hello there", course_ids=list(course_ids), people={}, schedule="ramp", status="active",
        approved_audience=100, launched_on=LAUNCH,
    )
    row = MkaCampaign(**{**values, **kw})
    db.add(row)
    await db.commit()
    return row.id


def budget(max_sends=100, **kw):
    return send.SendBudget(max_sends=max_sends, delay_seconds=0, **kw)


async def go(db, org, now, **kw):
    kw.setdefault("dry_run", False)
    kw.setdefault("budget", budget())
    return await run.run_org(db, org.id, now=now, **kw)


async def logs(db, **where):
    rows = (await db.execute(select(MkaAutomationSendLog).order_by(MkaAutomationSendLog.id))).scalars().all()
    return [r for r in rows if all(getattr(r, k) == v for k, v in where.items())]


async def coverage(db):
    c = MkaCampaignCoverage
    rows = (await db.execute(select(c.campaign_id, c.user_id, c.test_mode, c.covered_on))).all()
    return {(cid, uid, test): on for cid, uid, test, on in rows}


async def status(db, cid):
    return (await db.execute(select(MkaCampaign.status).where(MkaCampaign.id == cid))).scalar_one()


# --- one email per person per day ------------------------------------------------------------------------------


async def test_overlapping_campaigns_send_one_email(db, org, world, transport):
    await people(db, org.id, 60)
    due = await db.get(MkaCourseDue, THIRD)
    due.due_on = D(2027, 1, 25)
    await db.commit()
    a = await campaign(db, org.id, (CYBER, FOUNDATION), subject="First")
    b = await campaign(db, org.id, (FOUNDATION, THIRD), subject="Second", intro="From the second")
    r = await go(db, org, at(1, 12))
    assert (r["sent"], r["remaining"], r["failed"], r["already_handled"]) == (1, 0, 0, 0)
    (mail,) = transport.calls
    assert mail["to"] == "p60@mkausa.org"
    assert mail["subject"] == "Second" and "From the second" in mail["text"]  # the earliest due date leads
    assert [mail["text"].count(f"/course/c{cid}") for cid in (CYBER, FOUNDATION, THIRD)] == [1, 1, 1]
    assert mail["headers"] == {"Reply-To": "it@mkausa.org"}
    assert await coverage(db) == {(a, 60, False): LAUNCH, (b, 60, False): LAUNCH}
    (row,) = await logs(db)
    assert (row.kind, row.dedupe_key, row.user_id) == ("campaign", "campaign:2027-01-12:p60@mkausa.org", 60)


async def test_repeat_run_sends_nothing(db, org, world, transport):
    await people(db, org.id, 60, 61)
    await campaign(db, org.id)
    assert (await go(db, org, at(1, 12)))["sent"] == 2
    again = await go(db, org, at(1, 12, 20))
    assert (again["sent"], again["remaining"], again["already_handled"]) == (0, 0, 0)
    assert (await go(db, org, at(1, 13)))["sent"] == 0  # not a send day
    assert len(transport.calls) == 2


async def test_second_campaign_same_day_goes_next_day(db, org, world, transport):
    await people(db, org.id, 60)
    a = await campaign(db, org.id)
    await go(db, org, at(1, 12))
    b = await campaign(db, org.id, (FOUNDATION,))
    same_day = await go(db, org, at(1, 12, 18))
    # not "remaining": calling again today could never help
    assert (same_day["sent"], same_day["already_handled"], same_day["remaining"]) == (0, 1, 0)
    assert await coverage(db) == {(a, 60, False): LAUNCH}
    assert (await go(db, org, at(1, 13)))["sent"] == 1
    assert (await coverage(db))[(b, 60, False)] == D(2027, 1, 13)
    assert f"/course/c{CYBER}" not in transport.calls[1]["text"]  # campaign a is not due on the 13th


async def test_missed_days_give_one_email(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id)
    await go(db, org, at(1, 12))
    assert (await go(db, org, at(1, 20)))["sent"] == 1  # the 15th and the 19th were missed
    assert (await go(db, org, at(1, 20, 22)))["sent"] == 0
    assert (await go(db, org, at(1, 21)))["sent"] == 1


async def test_overlapping_runs_never_send_twice(db, engine, org, world, transport, monkeypatch):
    """The second run finishes completely after the first has chosen everyone and is about to claim its first person."""
    await people(db, org.id, 60, 61)
    cid = await campaign(db, org.id, escalation_emails=LEADERS, escalation_dates=["2027-01-12"])
    real, other = run.send_automation_email, {}

    async def racing(session, **kw):
        if not other:
            other["report"] = None
            async with async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as second:
                other["report"] = await run.run_org(second, org.id, dry_run=False, now=at(1, 12), budget=budget())
        return await real(session, **kw)

    monkeypatch.setattr(run, "send_automation_email", racing)
    first = await go(db, org, at(1, 12))
    assert (other["report"]["sent"], other["report"]["escalations"]) == (2, 2)
    assert (first["sent"], first["already_handled"], first["escalations"], first["remaining"]) == (0, 2, 0, 0)
    assert sorted(transport.to) == ["lead1@mkausa.org", "lead2@mkausa.org", "p60@mkausa.org", "p61@mkausa.org"]
    assert set(await coverage(db)) == {(cid, 60, False), (cid, 61, False)}


@pytest.mark.parametrize("age", [timedelta(minutes=1), timedelta(hours=3)])
async def test_an_unfinished_claim_is_never_sent_again_that_day(db, org, world, transport, age):
    """A claim left by a crash may already have been delivered: the next day's run catches up instead."""
    await people(db, org.id, 60)
    await campaign(db, org.id)
    key = "campaign:2027-01-12:p60@mkausa.org"
    db.add(MkaAutomationSendLog(org_id=org.id, kind="campaign", dedupe_key=key, to_email="p60@mkausa.org",
                                intended_email="p60@mkausa.org", subject="x", status="queued",
                                created_at=(at(1, 12) - age).replace(tzinfo=None)))
    await db.commit()
    r = await go(db, org, at(1, 12))
    assert (r["sent"], r["unconfirmed"], r["already_handled"], r["remaining"]) == (0, 1, 0, 0) and transport.calls == []
    assert await coverage(db) == {}
    assert (await go(db, org, at(1, 13)))["sent"] == 1


# --- progress ----------------------------------------------------------------------------------------------------


async def test_finished_course_leaves_next_email(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id, (CYBER, FOUNDATION))
    await go(db, org, at(1, 12))
    await progress(db, org.id, 60, CYBER, LESSONS[CYBER], "2027-01-13")
    await go(db, org, at(1, 15))
    first, second = transport.calls
    assert f"/course/c{CYBER}" in first["text"]
    assert f"/course/c{CYBER}" not in second["text"] and f"/course/c{FOUNDATION}" in second["text"]
    await progress(db, org.id, 60, FOUNDATION, LESSONS[FOUNDATION], "2027-01-16")
    assert (await go(db, org, at(1, 19)))["sent"] == 0


async def test_finished_between_selection_and_send_gets_nothing(db, org, world, transport, monkeypatch):
    await people(db, org.id, 60, 61)
    cid = await campaign(db, org.id)
    real, done = cp.load_people, []

    async def load(session, *args, **kw):
        if kw.get("user_id") == 60 and not done:
            done.append(1)
            await progress(db, org.id, 60, CYBER, LESSONS[CYBER], "2027-01-12")
        return await real(session, *args, **kw)

    monkeypatch.setattr(cp, "load_people", load)
    r = await go(db, org, at(1, 12))
    assert done and transport.to == ["p61@mkausa.org"]
    assert (r["sent"], r["remaining"], r["failed"]) == (1, 0, 0)
    assert set(await coverage(db)) == {(cid, 61, False)}


@pytest.mark.parametrize("change, left", [("paused", 0), ("cancelled", 0), ("edited", 1)])
async def test_campaign_changed_during_the_run_stops_its_emails(db, org, world, transport, monkeypatch, change, left):
    await people(db, org.id, 60, 61)
    cid = await campaign(db, org.id)
    real = run.send_automation_email

    async def sending(session, **kw):
        result = await real(session, **kw)
        row = await db.get(MkaCampaign, cid)
        row.version += 1
        if change == "edited":
            row.people = {"departments": ["maal"]}
        else:
            row.status = change
        await db.commit()
        return result

    monkeypatch.setattr(run, "send_automation_email", sending)
    r = await go(db, org, at(1, 12))
    assert transport.to == ["p60@mkausa.org"] and (r["sent"], r["remaining"]) == (1, left)


async def test_department_changed_during_the_run_is_seen(db, org, world, transport, monkeypatch):
    """The re-read takes attributes from the database, not from what the session already holds."""
    from sqlalchemy import update

    from src.db.mka_user_attributes import MkaUserAttributes

    await people(db, org.id, 60)
    await campaign(db, org.id, department="taleem")
    held = (await db.execute(select(MkaUserAttributes).where(MkaUserAttributes.user_id == 60))).scalars().one()
    real = cp.load_people

    async def load(session, *args, **kw):
        if kw.get("user_id") == 60:
            await db.execute(
                update(MkaUserAttributes).where(MkaUserAttributes.user_id == 60)
                .values(effective={**held.effective, "department": "maal"})
                .execution_options(synchronize_session=False)
            )
        return await real(session, *args, **kw)

    monkeypatch.setattr(cp, "load_people", load)
    assert (await go(db, org, at(1, 12)))["sent"] == 0 and transport.calls == []


async def test_finished_person_who_never_signed_in_gets_nothing(db, org, world, transport):
    await people(db, org.id, 60)
    await require(db, org.id, SIGNOFF)
    await attest(db, 60, 5001, "2026-11-20")  # a sign-off is no lesson progress, so it is no proof of a sign-in
    (p,) = await cp.load_people(db, org.id, [SIGNOFF], {}, day=D(2027, 1, 12))
    assert p.signed_in is False and p.owed == ()
    await campaign(db, org.id, (SIGNOFF,))
    r = await go(db, org, at(1, 12))
    assert (r["sent"], r["remaining"], r["already_handled"]) == (0, 0, 0) and transport.calls == []


async def test_signoff_course_whose_latest_cycle_is_past_its_deadline(db, org, world, transport):
    """The 2026-27 cycle ended on Dec 1: in January its sign-off still decides who is finished."""
    await people(db, org.id, 60, 61)
    await require(db, org.id, SIGNOFF)
    for uid in (60, 61):
        await progress(db, org.id, uid, SIGNOFF, LESSONS[SIGNOFF], "2027-01-05")
    await attest(db, 61, 5001, "2027-01-06")
    await campaign(db, org.id, (SIGNOFF,))
    await go(db, org, at(1, 12))
    assert transport.to == ["p60@mkausa.org"] and "sign-off needed" in transport.calls[0]["text"]


# --- who is mailed -------------------------------------------------------------------------------------------------


async def test_the_stored_department_limits_the_recipients(db, org, world, transport):
    await people(db, org.id, 60)
    await people(db, org.id, 61, department="maal")
    await campaign(db, org.id, people={"departments": ["taleem", "maal"]}, department="maal")
    await go(db, org, at(1, 12))
    assert transport.to == ["p61@mkausa.org"]


@pytest.mark.parametrize("state", ["draft", "pending_approval", "paused", "finished", "cancelled"])
async def test_only_active_campaigns_send(db, org, world, transport, state):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, status=state, escalation_emails=LEADERS, escalation_dates=["2027-01-12"])
    for now in (at(1, 12), at(2, 1)):
        r = await go(db, org, now)
        assert (r["sent"], r["escalations"], r["finished"]) == (0, 0, 0)
    assert transport.calls == [] and await status(db, cid) == state


@pytest.mark.parametrize("approved, now_count, pauses", [(50, 56, True), (50, 55, False), (10, 14, False)])
async def test_growth_pauses(db, org, world, transport, approved, now_count, pauses):
    uids = range(1000, 1000 + now_count)
    await people(db, org.id, *uids)
    # finished people count too
    await progress(db, org.id, 1000, CYBER, LESSONS[CYBER], "2027-01-05")
    cid = await campaign(db, org.id, approved_audience=approved)
    dry = await go(db, org, at(1, 12), dry_run=True)
    assert dry["paused"] == int(pauses) and await status(db, cid) == "active"
    r = await go(db, org, at(1, 12))
    assert (r["paused"], r["sent"]) == ((1, 0) if pauses else (0, now_count - 1))
    assert len(transport.calls) == r["sent"]
    assert await status(db, cid) == ("paused" if pauses else "active")


async def test_a_paused_campaign_does_not_hold_up_the_others(db, org, world, transport):
    await people(db, org.id, *range(60, 66))
    await people(db, org.id, 70, department="maal")
    grown = await campaign(db, org.id, (CYBER,), approved_audience=1, escalation_emails=LEADERS,
                           escalation_dates=["2027-01-12"])
    fine = await campaign(db, org.id, (FOUNDATION,), department="maal", approved_audience=1)
    r = await go(db, org, at(1, 12))
    assert (r["paused"], r["sent"], r["escalations"]) == (1, 1, 0)
    assert transport.to == ["p70@mkausa.org"] and f"/course/c{CYBER}" not in transport.calls[0]["text"]
    assert (await status(db, grown), await status(db, fine)) == ("paused", "active")


async def test_send_now_does_not_report_another_campaigns_pause(db, org, world, transport):
    await people(db, org.id, *range(60, 66))
    await people(db, org.id, 70, department="maal")
    grown = await campaign(db, org.id, (CYBER,), approved_audience=1)
    fine = await campaign(db, org.id, (FOUNDATION,), department="maal", approved_audience=1)
    r = await go(db, org, at(1, 12), only_campaign_id=fine)
    assert (r["paused"], r["sent"]) == (0, 1)
    assert (await status(db, grown), await status(db, fine)) == ("paused", "active")


async def test_an_active_campaign_without_an_approved_number_is_paused(db, org, world, transport):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, approved_audience=None)
    assert (await go(db, org, at(1, 12)))["paused"] == 1
    assert transport.calls == [] and await status(db, cid) == "paused"


# --- limits, failures ------------------------------------------------------------------------------------------------


async def test_capped_run_is_completed_by_next_call(db, org, world, transport):
    await people(db, org.id, *range(60, 65))
    await campaign(db, org.id)
    got = [await go(db, org, at(1, 12), budget=budget(2)) for _ in range(3)]
    assert [(r["sent"], r["remaining"]) for r in got] == [(2, 3), (2, 1), (1, 0)]
    assert [r["stop_reason"] for r in got] == ["send_cap_reached", "send_cap_reached", None]
    assert len(set(transport.to)) == len(transport.to) == 5


async def test_time_budget_stops_the_run(db, org, world, transport):
    await people(db, org.id, 60, 61)
    await campaign(db, org.id)
    ticks = iter([0.0, 1.0, 1.0])
    r = await go(db, org, at(1, 12), budget=budget(time_budget_seconds=10, clock=lambda: next(ticks, 99.0)))
    assert (r["sent"], r["remaining"], r["stop_reason"]) == (1, 1, "time_budget_reached")


async def test_failed_address_is_retried_then_left_alone_and_writes_no_coverage(db, org, world, transport, monkeypatch):
    monkeypatch.setenv("MKA_REMINDER_MAX_ADDRESS_FAILURES", "2")
    await people(db, org.id, 60, 61)
    cid = await campaign(db, org.id)
    transport.fail_for = {"p60@mkausa.org"}
    attempts = []
    transport.before = lambda kw: attempts.append(kw["to"])
    first = await go(db, org, at(1, 12))
    assert (first["sent"], first["failed"]) == (1, 1) and set(await coverage(db)) == {(cid, 61, False)}
    assert (await go(db, org, at(1, 13)))["failed"] == 1
    third = await go(db, org, at(1, 14))
    assert (third["failed"], third["sent"], third["remaining"], third["left_out"]) == (0, 0, 0, 1)
    assert attempts.count("p60@mkausa.org") == 2


async def test_failing_addresses_go_last(db, org, world, transport, monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_MAX_CONSECUTIVE_FAILURES", "2")
    await people(db, org.id, *range(60, 64))
    await campaign(db, org.id)
    transport.fail_for = {"p60@mkausa.org", "p61@mkausa.org"}
    first = await go(db, org, at(1, 12), budget=send.SendBudget())
    assert (first["sent"], first["remaining"], first["stop_reason"]) == (0, 2, "too_many_consecutive_failures")
    second = await go(db, org, at(1, 12), budget=send.SendBudget())
    assert (second["sent"], second["failed_today"]) == (2, 2)
    await people(db, org.id, 59, 64)
    transport.before = lambda kw: order.append(kw["to"])
    order = []
    await go(db, org, at(1, 13))
    assert [e[1:3] for e in order] == ["59", "64", "60", "61"]  # yesterday's failures after everybody else


async def test_one_broken_campaign_or_person_does_not_stop_the_others(db, org, world, transport, monkeypatch, caplog):
    await people(db, org.id, 60, 61, 62)
    await campaign(db, org.id, people={"department": ["taleem"]}, name="Secret name")  # refused by the people filter
    good = await campaign(db, org.id)
    real = svc.render_for

    def render(person, **kw):
        if person.user_id == 60:
            raise RuntimeError(person.email)
        return real(person, **kw)

    monkeypatch.setattr(svc, "render_for", render)
    with caplog.at_level(logging.INFO):
        r = await go(db, org, at(1, 12))
    assert (r["sent"], r["failed"], r["errors"]) == (2, 1, 1)
    assert set(await coverage(db)) == {(good, 61, False), (good, 62, False)}
    assert "user=60" in caplog.text
    assert "@mkausa.org" not in caplog.text and "Secret name" not in caplog.text and "Office" not in caplog.text


async def test_coverage_failure_after_a_send_does_not_send_again_that_day(db, org, world, transport, monkeypatch):
    await people(db, org.id, 60)
    await campaign(db, org.id)

    async def broken(*a, **kw):
        raise RuntimeError("db")

    monkeypatch.setattr(run, "_cover", broken)
    r = await go(db, org, at(1, 12))
    assert (r["sent"], r["failed"]) == (1, 0)
    r = await go(db, org, at(1, 12))
    assert (r["sent"], r["already_handled"], r["remaining"]) == (0, 1, 0) and len(transport.calls) == 1


async def test_run_all_isolates_orgs_and_shares_one_budget(db, org, other_org, world, transport, monkeypatch):
    await people(db, org.id, 60, 61)
    await add_course(db, other_org.id, 401, "course_o401", "Other", 1, 0, base=4000)
    await require(db, other_org.id, 401)
    await people(db, other_org.id, 80, 81)
    await campaign(db, org.id)
    await campaign(db, other_org.id, (401,))
    monkeypatch.setenv("MKA_AUTOMATION_RUN_SEND_CAP", "3")
    r = await run.run_all(db, dry_run=False, now=at(1, 12))
    assert (r["sent"], r["remaining"], r["stop_reason"]) == (3, 1, "send_cap_reached")

    real, broken_id = run.run_org, org.id

    async def one_broken(session, org_id, **kw):
        if org_id == broken_id:
            raise RuntimeError("boom")
        return await real(session, org_id, **kw)

    monkeypatch.setattr(run, "run_org", one_broken)
    r = await run.run_all(db, dry_run=False, now=at(1, 12))
    assert (r["sent"], r["errors"]) == (1, 1)


# --- day, schedule -----------------------------------------------------------------------------------------------------


async def test_the_day_is_the_compliance_timezone_day(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id)
    assert (await go(db, org, at(1, 12, 3)))["sent"] == 0  # still Jan 11 in New York
    assert (await go(db, org, at(1, 13, 3)))["sent"] == 1  # 22:00 on Jan 12
    assert (await logs(db))[0].dedupe_key.startswith("campaign:2027-01-12:")


async def test_launch_on_the_due_date_sends_once(db, org, world, transport):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, launched_on=DUE)
    assert (await go(db, org, at(1, 31)))["sent"] == 1
    assert (await go(db, org, at(1, 31, 20)))["sent"] == 0
    after = await go(db, org, at(2, 1))
    assert (after["sent"], after["finished"]) == (0, 1) and await status(db, cid) == "finished"


async def test_due_date_already_past_sends_nothing(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id, launched_on=D(2027, 2, 3))
    r = await go(db, org, at(2, 3))
    assert (r["sent"], r["finished"]) == (0, 1) and transport.calls == []


async def test_pace_switches_to_the_later_due_date_and_overdue_stays(db, org, world, transport):
    await people(db, org.id, 60)
    (await db.get(MkaCourseDue, CYBER)).due_on = D(2027, 1, 20)
    (await db.get(MkaCourseDue, FOUNDATION)).due_on = D(2027, 2, 28)
    await db.commit()
    cid = await campaign(db, org.id, (CYBER, FOUNDATION))
    sent = [d for d in range(12, 30) if (await go(db, org, at(1, d)))["sent"]]
    # daily up to Jan 20 (4 days before, and every second day before that), then Tuesdays and Fridays
    assert sent == [12, 14, 16, 17, 18, 19, 20, 22, 26, 29]
    assert "Was due Wednesday, January 20" in transport.calls[-1]["text"]
    assert await status(db, cid) == "active"


# --- test mode, dry run, switch -------------------------------------------------------------------------------------------


async def test_test_mode_coverage_does_not_count_live(db, org, world, transport, monkeypatch):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id)
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", TESTER)
    assert (await go(db, org, at(1, 12)))["sent"] == 1
    assert (await go(db, org, at(1, 12)))["sent"] == 0
    assert transport.to == [TESTER] and await coverage(db) == {(cid, 60, True): LAUNCH}
    monkeypatch.delenv("MKA_AUTOMATION_TEST_RECIPIENT")
    assert (await go(db, org, at(1, 12)))["sent"] == 1
    assert transport.to == [TESTER, "p60@mkausa.org"]
    assert await coverage(db) == {(cid, 60, True): LAUNCH, (cid, 60, False): LAUNCH}


async def snapshot(db):
    c = MkaCampaign
    rows = (await db.execute(select(c.id, c.status, c.version, c.updated_at).order_by(c.id))).all()
    return ([tuple(r) for r in rows], await coverage(db), len(await logs(db)))


async def test_dry_run_writes_nothing(db, org, world, transport, monkeypatch):
    monkeypatch.delenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED")  # a preview needs no switch
    await people(db, org.id, *range(60, 67))
    (await db.get(MkaCourseDue, THIRD)).due_on = D(2027, 1, 10)
    await db.commit()
    await campaign(db, org.id, escalation_emails=LEADERS, escalation_dates=["2027-01-12"])
    await campaign(db, org.id, (FOUNDATION,), approved_audience=1)
    await campaign(db, org.id, (THIRD,), launched_on=D(2027, 1, 4), escalation_emails=LEADERS[:1])
    before = await snapshot(db)
    r = await run.run_all(db, dry_run=True, now=at(1, 12))
    assert r == {"dry_run": True, "would_send": 7, "sent": 0, "failed": 0, "already_handled": 0, "remaining": 0,
                 "paused": 1, "finished": 1, "escalations": 3, "errors": 0, "left_out": 0, "unconfirmed": 0,
                 "failed_today": 0, "broken_courses": 0,
                 "stop_reason": None, "test_mode": False, "sending_off": "feature_off"}
    assert transport.calls == [] and await snapshot(db) == before


@pytest.mark.parametrize("off", ["MKA_AUTOMATION_CAMPAIGNS_ENABLED", "MKA_AUTOMATION_ENABLED"])
async def test_switch_off_sends_nothing(db, org, world, transport, monkeypatch, off):
    monkeypatch.delenv(off)
    await people(db, org.id, *range(60, 67))
    (await db.get(MkaCourseDue, THIRD)).due_on = D(2027, 1, 10)
    await db.commit()
    await campaign(db, org.id, escalation_emails=LEADERS, escalation_dates=["2027-01-12"])
    await campaign(db, org.id, (FOUNDATION,), approved_audience=1)  # would pause
    await campaign(db, org.id, (THIRD,), launched_on=D(2027, 1, 4))  # would finish
    before = await snapshot(db)
    for r in (await go(db, org, at(1, 12)), await run.run_all(db, dry_run=False, now=at(1, 12))):
        assert r["stop_reason"] == "feature_off"
        assert not any(r[k] for k in ("sent", "paused", "finished", "escalations", "failed"))
    assert transport.calls == [] and await snapshot(db) == before


@pytest.mark.parametrize("name, value, reason", [
    ("MKA_AUTOMATION_TEST_RECIPIENT", "not an address", "invalid_test_recipient"),
    ("LEARNHOUSE_PLATFORM_URL", "", "no_site"),
])
async def test_a_misconfigured_server_changes_nothing(db, org, world, transport, monkeypatch, name, value, reason):
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(svc, "site_url", lambda: None) if reason == "no_site" else None
    await people(db, org.id, *range(60, 67))
    await campaign(db, org.id, approved_audience=1)
    before = await snapshot(db)
    assert (await go(db, org, at(1, 12)))["stop_reason"] == reason
    assert transport.calls == [] and await snapshot(db) == before


# --- escalation -----------------------------------------------------------------------------------------------------------


async def test_escalation_once_per_date_and_final_then_finished(db, org, world, transport):
    await people(db, org.id, 60, 61)
    await progress(db, org.id, 61, CYBER, LESSONS[CYBER], "2027-01-05")
    cid = await campaign(db, org.id, schedule="once", escalation_emails=LEADERS,
                         escalation_dates=["2027-01-15", "2027-01-22", "2027-01-31"])

    async def leaders(now):
        transport.calls.clear()
        r = await go(db, org, now)
        mails = [c for c in transport.calls if c["to"] in LEADERS]
        assert r["escalations"] == len(mails)
        return sorted(c["to"] for c in mails), mails

    assert (await leaders(at(1, 14)))[0] == []
    to, mails = await leaders(at(1, 15))
    assert to == LEADERS
    assert mails[0]["subject"] == "January: 1 of 2 still to finish" and "Office 60" in mails[0]["text"]
    assert mails[0]["headers"] == {"Reply-To": "it@mkausa.org"}
    assert "https://ilm.example.test/dash/campaigns/campaign_" in mails[0]["text"]
    assert "/orgs/" not in mails[0]["text"] + mails[0]["body"]
    assert (await leaders(at(1, 15, 20)))[0] == [] and (await leaders(at(1, 18)))[0] == []
    assert (await leaders(at(1, 25)))[0] == LEADERS  # three days late still goes
    assert (await leaders(at(1, 31)))[0] == LEADERS
    assert await status(db, cid) == "active"
    assert (await leaders(at(2, 2)))[0] == LEADERS  # the final one, on no listed date
    assert await status(db, cid) == "finished"
    assert (await leaders(at(2, 3)))[0] == []
    assert [r.dedupe_key for r in await logs(db, kind="campaign_escalation", intended_email=LEADERS[0])] == [
        f"escalation:{cid}:2027-01-{d}:{LEADERS[0]}" for d in (15, 22, 31)
    ] + [f"escalation:{cid}:2027-02-01:{LEADERS[0]}"]


async def test_old_or_prelaunch_escalation_dates_are_not_sent(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id, schedule="once", escalation_emails=LEADERS, escalation_dates=["2027-01-11", "2027-01-15"])
    assert (await go(db, org, at(1, 12)))["escalations"] == 0  # Jan 11 was before the launch
    assert (await go(db, org, at(1, 19)))["escalations"] == 0  # Jan 15 is four days old


async def test_final_escalation_is_retried_before_the_campaign_finishes(db, org, world, transport):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS)
    transport.fail_for = {LEADERS[1]}
    r = await go(db, org, at(2, 1))
    assert (r["escalations"], r["failed"], r["finished"]) == (1, 1, 0) and await status(db, cid) == "active"
    transport.fail_for = set()
    r = await go(db, org, at(2, 2))
    assert (r["escalations"], r["finished"]) == (1, 1) and await status(db, cid) == "finished"
    assert sorted(transport.to) == LEADERS


async def test_a_dead_leader_address_cannot_keep_a_campaign_open(db, org, world, transport):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS)
    transport.fail_for = {LEADERS[1]}
    for day in (1, 2, 3):
        r = await go(db, org, at(2, day))
        assert (r["failed"], r["finished"]) == (1, 0)
    same_day = await go(db, org, at(2, 3, 20))
    assert (same_day["failed"], same_day["failed_today"], same_day["finished"]) == (0, 1, 0)
    last = await go(db, org, at(2, 4))
    assert (last["left_out"], last["finished"]) == (1, 1)
    assert await status(db, cid) == "finished" and transport.to == [LEADERS[0]]


async def test_budget_stop_keeps_the_final_escalation_for_the_next_call(db, org, world, transport):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS)
    r = await go(db, org, at(2, 1), budget=budget(1))
    assert (r["escalations"], r["finished"], r["stop_reason"]) == (1, 0, "send_cap_reached")
    r = await go(db, org, at(2, 1), budget=budget(1))
    assert (r["escalations"], r["finished"], r["stop_reason"]) == (1, 1, None) and await status(db, cid) == "finished"


async def test_an_unpublished_course_with_a_later_due_date_keeps_the_campaign_open(db, org, world, transport):
    from src.db.courses.courses import Course

    await people(db, org.id, 60)
    (await db.get(MkaCourseDue, FOUNDATION)).due_on = D(2027, 2, 28)
    (await db.get(Course, FOUNDATION)).published = False
    await db.commit()
    cid = await campaign(db, org.id, (CYBER, FOUNDATION))
    assert (await go(db, org, at(2, 1)))["finished"] == 0 and await status(db, cid) == "active"


async def test_escalation_goes_to_office_addresses_only(db, org, world, transport):
    await people(db, org.id, 60)
    await campaign(db, org.id, (CYBER,), schedule="once", escalation_emails=["x@example.invalid", LEADERS[0]],
                   escalation_dates=["2027-01-12"])
    assert (await go(db, org, at(1, 12)))["escalations"] == 1
    assert sorted(transport.to) == [LEADERS[0], "p60@mkausa.org"]


# --- never twice on one day, and nobody missing from the report ----------------------------------------------------------


@pytest.mark.parametrize("day", [D(2027, 1, 12), DUE])
async def test_a_failed_email_waits_for_the_next_day(db, org, world, transport, day):
    """A provider timeout may have delivered it. No exception on the last due date."""
    await people(db, org.id, 60)
    await campaign(db, org.id, launched_on=day)
    attempts = []
    transport.before = lambda kw: attempts.append(kw["to"])
    transport.fail_for = {"p60@mkausa.org"}
    now = at(day.month, day.day)
    assert (await go(db, org, now))["failed"] == 1
    transport.fail_for = set()
    for hours in (0, 1, 8):
        r = await go(db, org, now + timedelta(hours=hours))
        assert (r["sent"], r["failed"], r["failed_today"], r["remaining"]) == (0, 0, 1, 0)
    assert len(attempts) == 1
    r = await go(db, org, now + timedelta(days=1))
    assert (r["sent"], r["failed_today"]) == ((1, 0) if day != DUE else (0, 0))


def race(monkeypatch, engine, org_id, now, between):
    """Run a whole second call just before the first one's first claim."""
    real, state = run.send_automation_email, {}

    async def racing(session, **kw):
        if not state:
            state["second"] = None
            async with async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as second:
                state["second"] = await run.run_org(second, org_id, dry_run=False, now=now, budget=budget())
            between()
        return await real(session, **kw)

    monkeypatch.setattr(run, "send_automation_email", racing)
    return state


async def test_a_run_that_chose_before_the_failure_does_not_send_again(db, engine, org, world, transport, monkeypatch):
    await people(db, org.id, 60)
    await campaign(db, org.id)
    transport.fail_for = {"p60@mkausa.org"}
    state = race(monkeypatch, engine, org.id, at(1, 12), transport.fail_for.clear)
    first = await go(db, org, at(1, 12))
    assert state["second"]["failed"] == 1 and transport.calls == []
    assert (first["sent"], first["failed_today"], first["already_handled"]) == (0, 1, 0)


async def test_a_leader_who_failed_in_another_run_is_not_mailed_again_that_day(
    db, engine, org, world, transport, monkeypatch
):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS[:1])
    transport.fail_for = {LEADERS[0]}
    state = race(monkeypatch, engine, org.id, at(2, 1), transport.fail_for.clear)
    first = await go(db, org, at(2, 1))
    assert state["second"]["failed"] == 1 and transport.calls == []
    assert (first["failed_today"], first["finished"]) == (1, 0) and await status(db, cid) == "active"
    r = await go(db, org, at(2, 2))  # the same key may be claimed again on a later day
    assert (r["escalations"], r["finished"]) == (1, 1) and transport.to == LEADERS[:1]


@pytest.mark.parametrize("mark", [None, send.STALE_CLAIM_MARK])
async def test_a_crashed_leader_claim_is_unconfirmed_and_waits_for_the_next_day(db, org, world, transport, mark):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS[:1])
    db.add(MkaAutomationSendLog(
        org_id=org.id, kind="campaign_escalation", dedupe_key=f"escalation:{cid}:2027-02-01:{LEADERS[0]}",
        to_email=LEADERS[0], intended_email=LEADERS[0], subject="x", status="queued", error=mark,
        created_at=datetime(2027, 2, 1, 12)))
    await db.commit()
    r = await go(db, org, at(2, 1, 20))
    assert (r["unconfirmed"], r["escalations"], r["finished"]) == (1, 0, 0) and transport.calls == []
    r = await go(db, org, at(2, 2))
    # a second crash is never tried again, but it is still reported when the campaign finishes
    assert (r["unconfirmed"], r["escalations"], r["finished"]) == ((0, 1, 1) if mark is None else (1, 0, 1))


async def test_report_counts_reach_the_totals(db, org, world, transport):
    await people(db, org.id, 60, 61, 62)
    await campaign(db, org.id)

    def row(uid, day, state, fails=""):
        email = f"p{uid}@mkausa.org"
        db.add(MkaAutomationSendLog(
            org_id=org.id, kind="campaign", dedupe_key=f"campaign:2027-01-{day}:{email}", to_email=email,
            intended_email=email, subject="x", status=state, error=fails or None, created_at=datetime(2027, 1, day, 15)))

    row(60, 11, "failed", "X [fails=3]")
    row(61, 12, "queued")
    row(62, 12, "failed", "X [fails=1]")
    await db.commit()
    for dry in (True, False):
        r = await run.run_all(db, dry_run=dry, now=at(1, 12))
        assert (r["left_out"], r["unconfirmed"], r["failed_today"]) == (1, 1, 1)
        assert not any(r[k] for k in ("sent", "would_send", "already_handled", "remaining", "failed"))


async def test_one_leaders_exception_does_not_stop_the_others(db, org, world, transport, monkeypatch, caplog):
    await people(db, org.id, 60)
    cid = await campaign(db, org.id, escalation_emails=LEADERS)
    real = run.send_automation_email

    async def sending(session, **kw):
        if kw["to_email"] == LEADERS[0]:
            raise RuntimeError(kw["to_email"])
        return await real(session, **kw)

    monkeypatch.setattr(run, "send_automation_email", sending)
    with caplog.at_level(logging.INFO):
        r = await go(db, org, at(2, 1))
    assert (r["escalations"], r["failed"], r["errors"], r["finished"]) == (1, 1, 0, 0)
    assert transport.to == [LEADERS[1]] and await status(db, cid) == "active"
    assert f"campaign={cid}" in caplog.text and "@mkausa.org" not in caplog.text


# --- one campaign only (Send now) ------------------------------------------------------------------------------------------


async def test_only_one_campaign_still_adds_the_other_due_cards(db, org, world, transport):
    await people(db, org.id, 60)
    await people(db, org.id, 61, department="maal")
    one = await campaign(db, org.id, (CYBER,), department="taleem", escalation_emails=LEADERS[:1],
                         escalation_dates=["2027-01-12"])
    two = await campaign(db, org.id, (FOUNDATION,), escalation_emails=LEADERS[1:], escalation_dates=["2027-01-12"])
    r = await go(db, org, at(1, 12), only_campaign_id=one)
    assert (r["sent"], r["remaining"], r["escalations"]) == (1, 0, 1)
    assert transport.to == ["p60@mkausa.org", LEADERS[0]]
    assert f"/course/c{CYBER}" in transport.calls[0]["text"] and f"/course/c{FOUNDATION}" in transport.calls[0]["text"]
    assert set(await coverage(db)) == {(one, 60, False), (two, 60, False)}
    assert (await go(db, org, at(1, 12)))["sent"] == 1  # the daily run still reaches the other person


async def test_only_one_campaign_sends_nothing_once_its_own_course_is_finished(db, org, world, transport, monkeypatch):
    await people(db, org.id, 60)
    one = await campaign(db, org.id, (CYBER,))
    await campaign(db, org.id, (FOUNDATION,))
    real, done = cp.load_people, []

    async def load(session, *args, **kw):
        if kw.get("user_id") and not done:
            done.append(1)
            await progress(db, org.id, 60, CYBER, LESSONS[CYBER], "2027-01-12")
        return await real(session, *args, **kw)

    monkeypatch.setattr(cp, "load_people", load)
    r = await go(db, org, at(1, 12), only_campaign_id=one)
    assert done and (r["sent"], r["remaining"]) == (0, 0) and transport.calls == []


# --- the compliance reminder skip ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("manual", [None, SIGNOFF])
async def test_compliance_reminder_skips_person_emailed_today(db, org, world, transport, monkeypatch, manual):
    await people(db, org.id, 60)
    await campaign(db, org.id)
    who = {"p60@mkausa.org": object(), "other@mkausa.org": object()}

    async def pending(now):
        return (await rem.select_pending(db, org_id=org.id, people=who, today=rem.cycle_today(now), now=now,
                                         manual_course_id=manual)).pending

    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", TESTER)
    await go(db, org, at(1, 12))
    monkeypatch.delenv("MKA_AUTOMATION_TEST_RECIPIENT")
    assert await pending(at(1, 12, 20)) == ["other@mkausa.org", "p60@mkausa.org"]  # a test send reached nobody
    await go(db, org, at(1, 12))
    assert await pending(at(1, 12, 20)) == ["other@mkausa.org"]
    assert await pending(at(1, 13)) == ["other@mkausa.org", "p60@mkausa.org"]


async def test_last_login_makes_a_person_signed_in_on_the_reread(db, org, world, transport):
    await people(db, org.id, 60)
    (await db.get(User, 60)).last_login_at = "2027-01-02 10:00:00"
    await db.commit()
    await campaign(db, org.id)
    await go(db, org, at(1, 12))
    assert "First time on Ilm?" not in transport.calls[0]["text"]


# --- what the run report says about the setup ----------------------------------------------------------------------


@pytest.mark.parametrize("address", [TESTER, "not an address"])
async def test_report_says_test_mode_and_never_the_address(db, org, world, transport, monkeypatch, caplog, address):
    assert (await go(db, org, at(1, 12)))["test_mode"] is False
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", address)
    for dry_run in (True, False):
        report = await go(db, org, at(1, 12), dry_run=dry_run)
        assert report["test_mode"] is True and address not in str(report)
    assert (await run.run_all(db, dry_run=True, now=at(1, 12)))["test_mode"] is True
    assert address not in caplog.text


@pytest.mark.parametrize("break_it", ["optin", "unpublished", "no_due", "no_audience"])
async def test_broken_courses_counts_the_affected_campaigns(db, org, world, transport, break_it):
    await campaign(db, org.id, (CYBER, FOUNDATION))
    await campaign(db, org.id, (CYBER,))
    await campaign(db, org.id, (FOUNDATION,))
    assert (await go(db, org, at(1, 12), dry_run=True))["broken_courses"] == 0
    if break_it == "optin":
        (await db.get(MkaCourseAudience, CYBER)).mode = "optin"
    elif break_it == "unpublished":
        (await db.get(Course, CYBER)).published = False
    elif break_it == "no_due":
        await db.delete(await db.get(MkaCourseDue, CYBER))
    else:
        await db.delete(await db.get(MkaCourseAudience, CYBER))
    await db.commit()
    assert (await go(db, org, at(1, 12), dry_run=True))["broken_courses"] == 2
    assert (await run.run_all(db, dry_run=True, now=at(1, 12)))["broken_courses"] == 2


@pytest.mark.parametrize("gone", ["no_due", "no_audience"])
async def test_losing_the_later_due_date_holds_the_campaign_instead_of_finishing_it(db, org, world, transport, gone):
    await people(db, org.id, 60)
    (await db.get(MkaCourseDue, CYBER)).due_on = D(2027, 1, 14)
    await db.delete(await db.get(MkaCourseDue, FOUNDATION))
    if gone == "no_audience":
        await db.delete(await db.get(MkaCourseAudience, FOUNDATION))
    await db.commit()
    cid = await campaign(db, org.id, (CYBER, FOUNDATION), escalation_emails=LEADERS)
    r = await go(db, org, at(1, 15))
    assert (r["finished"], r["broken_courses"], r["sent"], r["escalations"]) == (0, 1, 0, 0)
    assert await status(db, cid) == "active" and transport.calls == []
    db.add(MkaCourseDue(course_id=FOUNDATION, org_id=org.id, due_on=D(2027, 1, 14)))
    await db.commit()
    assert (await go(db, org, at(1, 15)))["finished"] == 1 and await status(db, cid) == "finished"


async def test_a_test_mode_run_never_finishes_a_campaign(db, org, world, transport, monkeypatch):
    await people(db, org.id, 60)
    (await db.get(MkaCourseDue, CYBER)).due_on = D(2027, 1, 14)
    await db.commit()
    cid = await campaign(db, org.id, (CYBER,), escalation_emails=LEADERS)
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", TESTER)
    r = await go(db, org, at(1, 15))
    assert (r["escalations"], r["finished"], await status(db, cid)) == (len(LEADERS), 0, "active")
    monkeypatch.delenv("MKA_AUTOMATION_TEST_RECIPIENT")
    r = await go(db, org, at(1, 15))
    assert (r["escalations"], r["finished"], await status(db, cid)) == (len(LEADERS), 1, "finished")


async def test_send_now_reports_only_its_own_broken_course(db, org, world, transport):
    broken = await campaign(db, org.id, (CYBER,))
    fine = await campaign(db, org.id, (FOUNDATION,))
    (await db.get(MkaCourseAudience, CYBER)).mode = "optin"
    await db.commit()
    assert (await go(db, org, at(1, 12), only_campaign_id=fine))["broken_courses"] == 0
    assert (await go(db, org, at(1, 12), only_campaign_id=broken))["broken_courses"] == 1
