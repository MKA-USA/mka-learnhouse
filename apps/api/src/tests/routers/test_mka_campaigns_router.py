"""MKA fork: /mka/campaigns routes and the course due date (synthetic data on the compliance test world)."""

import csv
import io
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import event, update
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.courses.activities import Activity
from src.db.courses.courses import Course
from src.db.mka_automation import MkaAutomationSendLog
from src.db.mka_campaigns import MkaCampaign, MkaCampaignCoverage, MkaCourseDue
from src.db.mka_course_audience import MkaCourseAudience
from src.db.users import AnonymousUser, APITokenUser, PublicUser, User
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.email import pipeline as email_pipeline
from src.services.mka import campaign_run
from src.services.mka import campaigns as svc
from src.services.mka import campaigns_image, compliance, course_audience
from src.services.mka.campaign_people import CourseState, Person
from src.tests.routers.mka_compliance_world import add_attributes, add_course, add_user, build_world, progress

BASE = "/api/v1/mka/campaigns"
AUD = "/api/v1/mka/courses"
SITE = "https://ilm.example.test"
ORG = {"org_id": 1}
PLAIN, SIGNOFF = 301, 101
DUE = date(2027, 1, 31)

ADMIN, LEARNER, MAINT = 1, 2, 20
SUPER, HEAD, SADR, MOTAMID, MAINT_HEAD, RQAID, NAIB = 50, 70, 71, 72, 73, 74, 75
RECIPIENTS = (60, 61, 62)  # taleem, taleem, maal
# who is mailed by an "everyone" campaign: the three above plus the two @mkausa.org heads (70, 73)
ALL_COUNT, TALEEM_COUNT, MAAL_COUNT = 5, 4, 1

TALEEM_LOCAL = dict(level="local", department="taleem", role="nazim_dept", role_title="Nazim Taleem",
                    majlis="Albany", region="Northeast")
MAAL_LOCAL = dict(level="local", department="maal", role="nazim_dept", role_title="Nazim Maal",
                  majlis="Boston", region="Northeast")


def head_attrs(department="taleem", role="mohtamim"):
    return dict(level="national", department=department, role=role, role_title=f"Mohtamim {department}")


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(compliance, "today", lambda: "2027-01-05")  # a Tuesday
    monkeypatch.setattr(svc, "current_instant", lambda: datetime(2027, 1, 5, 12, tzinfo=timezone.utc))  # before the run
    monkeypatch.setenv("LEARNHOUSE_PLATFORM_URL", SITE)
    monkeypatch.setenv("MKA_COURSE_AUDIENCE_ENABLED", "true")
    monkeypatch.delenv("MKA_AUTOMATION_TEST_RECIPIENT", raising=False)
    monkeypatch.setenv("MKA_AUTOMATION_ENABLED", "1")
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "1")


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(email_pipeline, "deliver_message", lambda **kw: sent.append(kw))
    return sent


async def actor(db, org_id, uid, email, role_id=4, **eff):
    await add_user(db, org_id, uid, email, role_id)
    if eff:
        await add_attributes(db, uid, email, **eff)


async def require(db, org_id, course_id, *, due=DUE, mode="required", audience="everyone"):
    db.add(MkaCourseAudience(course_id=course_id, org_id=org_id, audience=audience, mode=mode))
    if due is not None:
        db.add(MkaCourseDue(course_id=course_id, org_id=org_id, due_on=due))
    await db.commit()


@pytest.fixture
async def world(db, org, other_org, admin_user, regular_user):
    w = await build_world(db, org, other_org, admin_user, regular_user)
    await add_course(db, org.id, PLAIN, "course_plain", "Cybersecurity", 4, 0, base=3000)
    await require(db, org.id, PLAIN)
    await require(db, org.id, SIGNOFF)
    await add_course(db, other_org.id, 401, "course_other", "Other", 1, 0, base=4000)
    await require(db, other_org.id, 401)

    await actor(db, org.id, 60, "t1@mkausa.org", **TALEEM_LOCAL)
    await actor(db, org.id, 61, "t2@mkausa.org", **TALEEM_LOCAL)
    await actor(db, org.id, 62, "m1@mkausa.org", **MAAL_LOCAL)
    await actor(db, org.id, SUPER, "super@mkausa.org")
    (await db.get(User, SUPER)).is_backoffice_staff = True
    (await db.get(User, ADMIN)).email = "admin@mkausa.org"
    await db.commit()
    await actor(db, org.id, HEAD, "head@mkausa.org", **head_attrs())
    await actor(db, org.id, SADR, "sadr@example.invalid", level="national", role="sadr", department=None)
    await actor(db, org.id, MOTAMID, "motamid@example.invalid", level="national", role="motamid", department=None)
    await actor(db, org.id, MAINT_HEAD, "maint.head@mkausa.org", 2, **head_attrs())
    await actor(db, org.id, RQAID, "rq@example.invalid", level="regional", role="regional_qaid",
                region="Northeast", department=None)
    await actor(db, org.id, NAIB, "naib.maal@example.invalid", **head_attrs("maal", "naib_mohtamim"))
    return w


def user(uid):
    return PublicUser(id=uid, username=f"u{uid}", first_name="F", last_name="L", email=f"u{uid}@x.invalid",
                      user_uuid=f"user_{uid}")


def token(org_id=1):
    rights = {"courses": {"action_read": True, "action_update": True},
              "organizations": {"action_read": True, "action_update": True}}
    return APITokenUser(org_id=org_id, rights=rights, token_name="t")


def client(db, principal):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    for dep in (get_current_user, get_authenticated_user, require_authenticated_user_or_api_token):
        app.dependency_overrides[dep] = lambda: principal
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def payload(**kw):
    body = {"name": "Cyber January", "subject": "Courses to finish", "intro": "Please finish.",
            "course_ids": [PLAIN], "people": {}, "schedule": "ramp",
            "escalation_emails": ["leader@mkausa.org"], "escalation_dates": ["2027-01-15"]}
    body.update(kw)
    return body


async def call(db, uid, method, path, json=None, params=ORG, base=BASE):
    principal = uid if not isinstance(uid, int) else user(uid)
    async with client(db, principal) as c:
        return await c.request(method, f"{base}{path}", json=json, params=params)


async def create(db, uid=ADMIN, **kw):
    r = await call(db, uid, "POST", "/", payload(**kw))
    assert r.status_code == 200, r.text
    return r.json()


async def act(db, uid, camp, action, **body):
    if "expected_count" in body:  # everyone in these tests still owes a course unless a test says otherwise
        body.setdefault("expected_to_email", body["expected_count"])
    return await call(db, uid, "POST", f"/{camp['campaign_uuid']}/{action}", {"version": camp["version"], **body})


async def launch(db, camp, uid=ADMIN):
    r = await act(db, uid, camp, "launch", expected_count=camp["audience_count"],
                  expected_to_email=camp["to_email_count"])
    assert r.status_code == 200, r.text
    return r.json()


# --- who may do what ---------------------------------------------------------------------------------------

VIEWERS = {ADMIN, SUPER, HEAD, MAINT_HEAD, SADR, MOTAMID, 22}
DRAFTERS = {ADMIN, SUPER, HEAD, MAINT_HEAD, 22}  # 22 is a national Aitmad Mohtamim
ADMINS = {ADMIN, SUPER}
HEADS = {HEAD, MAINT_HEAD, 22}
EVERYONE = (ADMIN, SUPER, HEAD, MAINT_HEAD, SADR, MOTAMID, 22, MAINT, RQAID, LEARNER, 25, "token")


@pytest.mark.parametrize("who", EVERYONE)
async def test_access_matrix(db, world, outbox, who):
    camp = await create(db, HEAD)  # a taleem campaign
    uuid = camp["campaign_uuid"]
    principal = token() if who == "token" else who
    mine = who in ADMINS or who in {HEAD, MAINT_HEAD}  # may work on a taleem campaign
    sees = who in ADMINS or who in {HEAD, MAINT_HEAD, SADR, MOTAMID, 22}

    async def status(method, path, json=None):
        return (await call(db, principal, method, path, json)).status_code

    r = await call(db, principal, "GET", "/access")
    if who == "token":
        assert r.status_code == 403
    else:
        assert r.status_code == 200 and r.json()["can_view"] is (who in VIEWERS)
        assert r.json()["is_admin"] is (who in ADMINS)

    assert await status("GET", "/") == (200 if who in VIEWERS else 403)
    assert await status("GET", f"/{uuid}") == (200 if sees else 403)
    assert await status("GET", f"/{uuid}/results") == (200 if sees else 403)
    assert await status("GET", f"/{uuid}/results.csv") == (200 if who in ADMINS else 403)
    assert await status("GET", "/courses") == (200 if who in DRAFTERS else 403)
    assert await status("POST", "/", payload()) == (200 if who in DRAFTERS else 403)
    assert await status("POST", "/preview", payload()) == (200 if who in DRAFTERS else 403)
    # 22 is a head of another department who can also see everything: may not touch taleem's campaign
    refused = (403,) if who != 22 else (403, 404)
    for method, path, body in (("POST", f"/{uuid}/test", {}), ("PUT", f"/{uuid}", {**payload(), "version": 1})):
        code = await status(method, path, body)
        assert (code == 200) if mine else (code in refused), (path, code)

    version = (await call(db, ADMIN, "GET", f"/{uuid}")).json()["version"]
    submit = await status("POST", f"/{uuid}/submit", {"version": version})
    assert (submit == 200) if who in {HEAD, MAINT_HEAD} else (submit in refused)

    for action, body in (("launch", {"expected_count": TALEEM_COUNT, "expected_to_email": TALEEM_COUNT}), ("return", {"note": "x"}), ("pause", {}),
                         ("resume", {"expected_count": TALEEM_COUNT, "expected_to_email": TALEEM_COUNT}), ("cancel", {})):
        if who in ADMINS:
            continue
        assert await status("POST", f"/{uuid}/{action}", {"version": version, **body}) == 403, action

    due = await call(db, principal, "PUT", "/course_plain/audience/due", {"due_on": "2027-02-01"}, base=AUD)
    assert due.status_code == (200 if who in ADMINS else 403)


async def test_anonymous_is_refused_everywhere_but_the_course_image(db, world):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: AnonymousUser()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        for method, path in (("GET", "/access"), ("GET", "/"), ("GET", "/courses"), ("POST", "/preview"),
                             ("GET", "/campaign_x/results.csv"), ("POST", "/campaign_x/launch")):
            r = await c.request(method, f"{BASE}{path}", params=ORG, json={"version": 1, "expected_count": 1})
            assert r.status_code == 401, path


async def test_access_shapes(db, world):
    async def got(uid):
        return (await call(db, uid, "GET", "/access")).json()

    assert await got(ADMIN) == {"can_view": True, "is_admin": True, "view_all": True, "department": None}
    assert await got(HEAD) == {"can_view": True, "is_admin": False, "view_all": False, "department": "taleem"}
    assert await got(NAIB) == {"can_view": True, "is_admin": False, "view_all": False, "department": "maal"}
    assert await got(SADR) == {"can_view": True, "is_admin": False, "view_all": True, "department": None}
    assert await got(LEARNER) == {"can_view": False, "is_admin": False, "view_all": False, "department": None}
    r = await call(db, ADMIN, "GET", "/access", params={"org_id": 2})  # not a member there
    assert r.status_code == 200 and r.json()["can_view"] is False


async def test_national_office_holding_an_org_role_still_only_views(db, world):
    await actor(db, 1, 82, "maint.sadr@example.invalid", 2, level="national", role="sadr", department=None)
    access = (await call(db, 82, "GET", "/access")).json()
    assert access == {"can_view": True, "is_admin": False, "view_all": True, "department": None}
    assert (await call(db, 82, "POST", "/", payload())).status_code == 403


async def test_maintainer_who_is_mohtamim_is_a_head_not_an_admin(db, world):
    access = (await call(db, MAINT_HEAD, "GET", "/access")).json()
    assert access == {"can_view": True, "is_admin": False, "view_all": False, "department": "taleem"}
    camp = await create(db, MAINT_HEAD)
    assert camp["department"] == "taleem"
    assert (await act(db, MAINT_HEAD, camp, "launch", expected_count=camp["audience_count"])).status_code == 403


async def test_unproven_or_stale_head_gets_nothing(db, world):
    await actor(db, 1, 80, "stale.head@mkausa.org", stale=True, **head_attrs())
    await add_user(db, 1, 81, "unproven.head@mkausa.org")
    await add_attributes(db, 81, "unproven.head@mkausa.org", email_seen="old@mkausa.org", **head_attrs())
    for uid in (80, 81):
        assert (await call(db, uid, "GET", "/access")).json()["can_view"] is False
        assert (await call(db, uid, "POST", "/", payload())).status_code == 403


# --- a head stays in their department ------------------------------------------------------------------------


async def test_head_cannot_widen_department(db, world):
    camp = await create(db, HEAD, people={"departments": ["maal"]}, department="maal")
    assert camp["department"] == "taleem" and camp["people"]["departments"] == ["taleem"]
    assert camp["audience_count"] == TALEEM_COUNT

    for body in (payload(people={"departments": ["maal"]}), payload(department="maal")):
        got = (await call(db, HEAD, "POST", "/preview", body)).json()
        assert got["audience_count"] == TALEEM_COUNT
    assert (await call(db, ADMIN, "POST", "/preview", payload(people={"departments": ["maal"]}))).json()[
        "audience_count"] == MAAL_COUNT

    results = (await call(db, HEAD, "GET", f"/{camp['campaign_uuid']}/results")).json()
    assert {p["department"] for p in results["outstanding"]} == {"taleem"}
    # even if the stored people filter is tampered with, the department column still limits every read
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    row.people = {}
    db.add(row)
    await db.commit()
    assert (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}")).json()["audience_count"] == TALEEM_COUNT


async def test_admin_preview_of_a_head_campaign_keeps_its_department(db, world):
    camp = await create(db, HEAD)
    r = await call(db, ADMIN, "POST", "/preview", payload(campaign_uuid=camp["campaign_uuid"]))
    assert r.json()["audience_count"] == TALEEM_COUNT
    r = await call(db, ADMIN, "PUT", f"/{camp['campaign_uuid']}", {**payload(), "version": camp["version"]})
    assert r.json()["department"] == "taleem" and r.json()["audience_count"] == TALEEM_COUNT


async def test_admin_cannot_pass_a_department_that_would_be_ignored(db, world):
    assert (await call(db, ADMIN, "POST", "/", payload(department="maal"))).status_code == 422


async def test_heads_see_only_their_departments_campaigns(db, world):
    everyone = await create(db, ADMIN, name="All")
    mine = await create(db, HEAD, name="Taleem")
    theirs = await create(db, NAIB, name="Maal")

    async def names(uid):
        return {c["name"] for c in (await call(db, uid, "GET", "/")).json()["campaigns"]}

    assert await names(HEAD) == {"Taleem"}
    assert await names(NAIB) == {"Maal"}
    assert await names(SADR) == {"All", "Taleem", "Maal"}
    for camp in (everyone, theirs):
        uuid = camp["campaign_uuid"]
        assert (await call(db, HEAD, "GET", f"/{uuid}")).status_code == 404
        assert (await call(db, HEAD, "GET", f"/{uuid}/results")).status_code == 404
        assert (await call(db, HEAD, "PUT", f"/{uuid}", {**payload(), "version": 1})).status_code == 404
        assert (await call(db, HEAD, "POST", f"/{uuid}/test", {})).status_code == 404
        assert (await call(db, HEAD, "POST", "/preview", payload(campaign_uuid=uuid))).status_code == 404
        assert (await act(db, HEAD, camp, "submit")).status_code == 404
    assert mine["department"] == "taleem"


async def test_other_org_campaign_is_404(db, world):
    camp = await create(db)
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    row.org_id = 2
    db.add(row)
    await db.commit()
    uuid = camp["campaign_uuid"]
    for method, path, body in (
        ("GET", f"/{uuid}", None), ("GET", f"/{uuid}/results", None), ("GET", f"/{uuid}/results.csv", None),
        ("PUT", f"/{uuid}", {**payload(), "version": 1}), ("POST", f"/{uuid}/test", {}),
        ("POST", f"/{uuid}/launch", {"version": 1, "expected_count": ALL_COUNT, "expected_to_email": ALL_COUNT}),
        ("POST", f"/{uuid}/cancel", {"version": 1}),
    ):
        assert (await call(db, ADMIN, method, path, body)).status_code == 404, path
    assert (await call(db, ADMIN, "GET", "/")).json()["campaigns"] == []
    assert (await call(db, ADMIN, "GET", f"/{uuid}", params={"org_id": 2})).status_code == 403
    # another org's course can never be put in a campaign
    assert (await call(db, ADMIN, "POST", "/", payload(course_ids=[401]))).status_code == 422


# --- input ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("address", ["a@gmail.com", "a@mkausa.org.evil.com", "a@evilmkausa.org",
                                     "a@mkausa.org,b@gmail.com", "x@gmail.com <a@mkausa.org>"])
async def test_rejects_outside_escalation_address(db, world, address):
    r = await call(db, ADMIN, "POST", "/", payload(escalation_emails=[address]))
    assert r.status_code == 422
    assert (await db.execute(select(MkaCampaign))).scalars().all() == []


@pytest.mark.parametrize("bad", [
    {"name": "x" * 121}, {"name": "  "}, {"subject": "x" * 151}, {"subject": ""}, {"intro": "x" * 1001},
    {"course_ids": []}, {"course_ids": list(range(1, 10))}, {"course_ids": [999]},
    {"escalation_emails": [f"a{i}@mkausa.org" for i in range(11)]},
    {"escalation_dates": [f"2027-01-{i:02d}" for i in range(1, 12)]}, {"escalation_dates": ["soon"]},
    {"schedule": "daily"}, {"people": {"departments": ["nope"]}}, {"people": {"regions": ["x"]}},
    {"peeple": {}},
])
async def test_limits_and_validation(db, world, bad):
    assert (await call(db, ADMIN, "POST", "/", payload(**bad))).status_code == 422


async def test_limits_are_inclusive(db, world):
    camp = await create(db, name="n" * 120, subject="s" * 150, intro="i" * 1000,
                        escalation_emails=[f"A{i}@MKAUSA.ORG" for i in range(10)])
    assert camp["escalation_emails"][0] == "a0@mkausa.org"


async def test_put_needs_the_current_version(db, world):
    camp = await create(db)
    path = f"/{camp['campaign_uuid']}"
    ok = await call(db, ADMIN, "PUT", path, {**payload(name="Two"), "version": 1})
    assert ok.status_code == 200 and ok.json()["version"] == 2 and ok.json()["name"] == "Two"
    assert (await call(db, ADMIN, "PUT", path, {**payload(name="Three"), "version": 1})).status_code == 409


# --- states -----------------------------------------------------------------------------------------------


async def test_head_cannot_launch(db, world):
    camp = await create(db, HEAD)
    assert (await act(db, HEAD, camp, "launch", expected_count=TALEEM_COUNT)).status_code == 403
    pending = (await act(db, HEAD, camp, "submit")).json()
    assert pending["status"] == "pending_approval"
    assert (await act(db, HEAD, pending, "launch", expected_count=TALEEM_COUNT)).status_code == 403


async def test_admin_launch_records_approval(db, world):
    camp = await create(db)
    got = await launch(db, camp)
    assert (got["status"], got["approved_audience"], got["launched_on"]) == ("active", ALL_COUNT, "2027-01-05")
    assert got["next_send"] == "2027-01-05"
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    await db.refresh(row)
    assert row.approved_by == ADMIN


async def test_head_edit_returns_pending_to_draft(db, world):
    camp = await create(db, HEAD)
    pending = (await act(db, HEAD, camp, "submit")).json()
    r = await call(db, HEAD, "PUT", f"/{camp['campaign_uuid']}", {**payload(name="New"), "version": pending["version"]})
    assert r.status_code == 200 and r.json()["status"] == "draft"


async def test_head_edit_of_a_running_campaign_needs_approval_again(db, world):
    live = await launch(db, await create(db, HEAD))
    r = await call(db, HEAD, "PUT", f"/{live['campaign_uuid']}", {**payload(), "version": live["version"]})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["approved_audience"]) == ("draft", None)


async def test_admin_edit_keeps_a_running_campaign_active(db, world):
    live = await launch(db, await create(db))
    r = await call(db, ADMIN, "PUT", f"/{live['campaign_uuid']}", {**payload(name="N"), "version": live["version"]})
    assert (r.json()["status"], r.json()["approved_audience"]) == ("active", ALL_COUNT)


async def test_double_launch_one_wins(db, world):
    camp = await create(db)
    first = await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT)
    second = await act(db, SUPER, camp, "launch", expected_count=ALL_COUNT)
    assert (first.status_code, second.status_code) == (200, 409)
    # a fresh version does not relaunch an active campaign either
    assert (await act(db, ADMIN, first.json(), "launch", expected_count=ALL_COUNT)).status_code == 409


async def test_status_change_loses_against_a_concurrent_one(db, world):
    """The UPDATE itself is conditional: a stale in-memory campaign cannot win."""
    await create(db)
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    stale = SimpleNamespace(id=row.id, org_id=row.org_id, status="draft", version=1)
    await svc.update_if_unchanged(db, stale, 1, status="active")
    with pytest.raises(Exception) as exc:
        await svc.update_if_unchanged(db, stale, 1, status="cancelled")
    assert exc.value.status_code == 409


async def test_launch_refused_when_count_changed(db, world):
    camp = await create(db)
    await actor(db, 1, 90, "new@mkausa.org", **TALEEM_LOCAL)
    r = await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT)
    assert r.status_code == 409 and r.json()["detail"]["audience_count"] == ALL_COUNT + 1
    assert (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}")).json()["status"] == "draft"


async def test_launch_needs_a_course_not_yet_due_past(db, world):
    camp = await create(db)
    due = await db.get(MkaCourseDue, PLAIN)
    due.due_on = date(2027, 1, 4)
    db.add(due)
    await db.commit()
    assert (await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT)).status_code == 422
    due.due_on = date(2027, 1, 5)  # today still counts
    db.add(due)
    await db.commit()
    assert (await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT)).status_code == 200


async def test_return_pause_resume_cancel(db, world):
    camp = await create(db, HEAD)
    assert (await act(db, ADMIN, camp, "return", note="no")).status_code == 409  # still a draft
    assert (await act(db, ADMIN, camp, "pause")).status_code == 409
    pending = (await act(db, HEAD, camp, "submit")).json()
    back = (await act(db, ADMIN, pending, "return", note="Shorter subject")).json()
    assert (back["status"], back["review_note"]) == ("draft", "Shorter subject")
    resubmitted = (await act(db, HEAD, back, "submit")).json()
    assert resubmitted["review_note"] is None

    live = await launch(db, resubmitted)
    paused = (await act(db, ADMIN, live, "pause")).json()
    assert paused["status"] == "paused" and paused["next_send"] is None
    await actor(db, 1, 90, "new@mkausa.org", **TALEEM_LOCAL)
    assert (await act(db, ADMIN, paused, "resume", expected_count=TALEEM_COUNT)).status_code == 409
    resumed = (await act(db, ADMIN, paused, "resume", expected_count=TALEEM_COUNT + 1)).json()
    assert (resumed["status"], resumed["approved_audience"]) == ("active", TALEEM_COUNT + 1)
    cancelled = (await act(db, ADMIN, resumed, "cancel")).json()
    assert cancelled["status"] == "cancelled"
    assert (await act(db, ADMIN, cancelled, "resume", expected_count=TALEEM_COUNT + 1)).status_code == 409
    assert (await act(db, ADMIN, cancelled, "cancel")).status_code == 409
    r = await call(db, ADMIN, "PUT", f"/{camp['campaign_uuid']}", {**payload(), "version": cancelled["version"]})
    assert r.status_code == 409


# --- preview, test, courses ---------------------------------------------------------------------------------


async def test_preview_renders_a_sample_and_writes_nothing(db, world):
    r = await call(db, ADMIN, "POST", "/preview", payload())
    got = r.json()
    assert set(got) == {"audience_count", "to_email_count", "sample_html", "sample_subject", "message"}
    assert (got["audience_count"], got["to_email_count"]) == (ALL_COUNT, ALL_COUNT)
    assert got["sample_subject"] == "Courses to finish"
    assert f'href="{SITE}/course/plain"' in got["sample_html"]  # the "course_" prefix is dropped
    assert f"{SITE}/emails/mka/mka-usa-logo-dark.png" in got["sample_html"]
    assert "it@mkausa.org" in got["sample_html"]
    for model in (MkaCampaign, MkaAutomationSendLog, MkaCampaignCoverage):
        assert (await db.execute(select(model))).scalars().all() == []


async def test_test_send_goes_only_to_the_caller_and_never_counts(db, world, outbox):
    camp = await create(db, HEAD)
    r = await call(db, HEAD, "POST", f"/{camp['campaign_uuid']}/test", {})
    assert r.status_code == 200 and r.json() == {"status": "sent", "to": "head@mkausa.org", "test_mode": False}
    assert [m["to"] for m in outbox] == ["head@mkausa.org"]
    assert outbox[0]["headers"] == {"Reply-To": "it@mkausa.org"} and outbox[0]["text"]
    logs = (await db.execute(select(MkaAutomationSendLog))).scalars().all()
    assert [(x.kind, x.intended_email) for x in logs] == [("campaign_test", "head@mkausa.org")]
    assert (await db.execute(select(MkaCampaignCoverage))).scalars().all() == []
    # it can be repeated
    assert (await call(db, HEAD, "POST", f"/{camp['campaign_uuid']}/test", {})).json()["status"] == "sent"


async def test_test_send_refused_when_switched_off_or_outside_address(db, world, outbox, monkeypatch):
    camp = await create(db)
    path = f"/{camp['campaign_uuid']}/test"
    (await db.get(User, SUPER)).email = "super@gmail.com"
    await db.commit()
    assert (await call(db, SUPER, "POST", path, {})).status_code == 422
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "0")
    assert (await call(db, ADMIN, "POST", path, {})).status_code == 409
    assert outbox == []
    # drafting still works with the switch off
    assert (await call(db, ADMIN, "POST", "/", payload())).status_code == 200


async def test_courses_lists_usable_courses_and_warns_on_unpublished_signoff(db, world):
    async def courses():
        r = await call(db, HEAD, "GET", "/courses")
        return {c["course_id"]: c for c in r.json()["courses"]}

    got = await courses()
    assert set(got) == {PLAIN, SIGNOFF}
    assert got[PLAIN] == {"course_id": PLAIN, "course_uuid": "course_plain", "name": "Cybersecurity",
                          "due_on": "2027-01-31", "image_url": None, "signoff_unpublished": False}
    assert got[SIGNOFF]["signoff_unpublished"] is False
    activity = await db.get(Activity, 1005)  # the sign-off activity of course 101
    activity.published = False
    db.add(activity)
    await db.commit()
    assert (await courses())[SIGNOFF]["signoff_unpublished"] is True


# --- results ----------------------------------------------------------------------------------------------


def person(uid, *statuses, signed_in=True):
    courses = tuple(CourseState(i, f"C{i}", DUE, s, 0, 1) for i, s in enumerate(statuses))
    return Person(uid, f"p{uid}@mkausa.org", "Nazim", "taleem", signed_in, courses)


def test_people_counts_puts_each_person_in_one_group():
    people = [
        person(1, "finished", signed_in=False),  # finished wins over never signed in
        person(2, "not_started", signed_in=False),
        person(3, "not_started", "not_started"),
        person(4, "not_started", "finished"),
        person(5, "signoff_needed"),
        person(6, "not_started", "in_progress"),
    ]
    got = svc.people_counts(people)
    assert got == {"never_signed_in": 1, "not_started": 1, "in_progress": 3, "finished": 1}
    assert sum(got.values()) == len(people)
    assert svc.people_counts([]) == {"never_signed_in": 0, "not_started": 0, "in_progress": 0, "finished": 0}


async def test_results_and_history(db, world, outbox):
    live = await launch(db, await create(db))
    uuid = live["campaign_uuid"]
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    common = dict(org_id=1, to_email="t1@mkausa.org", intended_email="t1@mkausa.org", subject="s",
                  created_at=datetime(2027, 1, 5, 15, 0))
    db.add(MkaAutomationSendLog(kind="campaign", dedupe_key="campaign:2027-01-04:t1@mkausa.org", status="sent",
                                **{**common, "created_at": datetime(2027, 1, 4, 15, 0)}))  # before the launch
    db.add(MkaAutomationSendLog(kind="campaign", dedupe_key="campaign:2027-01-05:t1@mkausa.org", status="failed",
                                error="SMTPError [fails=1]", **common))
    db.add(MkaAutomationSendLog(kind="campaign_test", dedupe_key="campaign_test:1:x", status="sent", **common))
    db.add(MkaAutomationSendLog(kind="campaign_escalation", dedupe_key=f"escalation:{row.id}:2027-01-15:t1@mkausa.org",
                                status="sent", **common))
    db.add(MkaAutomationSendLog(kind="campaign_escalation",
                                dedupe_key=f"escalation:{row.id}9:2027-01-15:t1@mkausa.org", status="sent", **common))
    await db.commit()
    got = (await call(db, SADR, "GET", f"/{uuid}/results")).json()
    assert got["total"] == ALL_COUNT and sum(got["counts"].values()) == ALL_COUNT
    assert len(got["outstanding"]) == ALL_COUNT
    assert sorted((h["kind"], h["status"]) for h in got["history"]) == [
        ("campaign", "failed"), ("campaign_escalation", "sent")]


async def test_csv_formula_cells_are_neutralised(db, world):
    bad = dict(TALEEM_LOCAL, role_title='=HYPERLINK("http://evil.invalid","x")', majlis="Albany")
    await actor(db, 1, 91, "evil@mkausa.org", **bad)
    course = await db.get(Course, PLAIN)
    course.name = "+SUM(A1)"
    db.add(course)
    await db.commit()
    camp = await create(db)
    r = await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}/results.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and r.headers["cache-control"] == "private, no-store"
    rows = list(csv.reader(io.StringIO(r.text)))
    assert any(row[1].startswith("'=HYPERLINK") for row in rows[1:])
    assert {row[5] for row in rows[1:]} == {"'+SUM(A1)"}
    assert not any(cell[:1] in ("=", "+", "-", "@") for row in rows for cell in row)


async def test_query_count_does_not_grow_with_people(db, world):
    camp = await launch(db, await create(db))
    engine = db.get_bind()
    engine = getattr(engine, "sync_engine", engine)

    async def measure():
        seen = []

        def note(*args):
            seen.append(1)

        event.listen(engine, "before_cursor_execute", note)
        try:
            await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}/results")
        finally:
            event.remove(engine, "before_cursor_execute", note)
        return len(seen)

    before = await measure()
    for uid in range(200, 220):
        await actor(db, 1, uid, f"x{uid}@mkausa.org", **TALEEM_LOCAL)
    assert await measure() == before > 0


# --- the course image --------------------------------------------------------------------------------------


async def thumbnail(db, tmp_path, monkeypatch, data: bytes, name="thumb.png"):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "content" / "orgs" / "org_test" / "courses" / "course_plain" / "thumbnails"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    course = await db.get(Course, PLAIN)
    course.thumbnail_image = name
    db.add(course)
    await db.commit()


def png(width, height, mode="RGBA"):
    out = io.BytesIO()
    Image.new(mode, (width, height), (10, 120, 200, 128) if mode == "RGBA" else 0).save(out, "PNG")
    return out.getvalue()


async def image(db, path="course_plain"):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: AnonymousUser()  # no sign-in
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(f"{BASE}/course-image/{path}.jpg")


@pytest.mark.parametrize("size,expected", [((2400, 2400), (1200, 675)), ((800, 200), (356, 200))])
async def test_course_image_is_a_small_public_jpeg(db, world, tmp_path, monkeypatch, size, expected):
    await thumbnail(db, tmp_path, monkeypatch, png(*size), name=f"t{size[0]}.png")
    r = await image(db)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "public, max-age=86400"
    got = Image.open(io.BytesIO(r.content))
    assert got.format == "JPEG" and got.size == expected
    assert (await image(db)).content == r.content


async def test_course_image_url_is_on_the_card(db, world, tmp_path, monkeypatch):
    await thumbnail(db, tmp_path, monkeypatch, png(320, 180), name="card.png")
    url = f"{SITE}/api/v1/mka/campaigns/course-image/course_plain.jpg"
    courses = (await call(db, ADMIN, "GET", "/courses")).json()["courses"]
    assert {c["course_id"]: c["image_url"] for c in courses}[PLAIN] == url
    assert url in (await call(db, ADMIN, "POST", "/preview", payload())).json()["sample_html"]


async def test_course_image_404s(db, world, tmp_path, monkeypatch):
    assert (await image(db)).status_code == 404  # no thumbnail
    assert (await image(db, "course_nope")).status_code == 404
    await thumbnail(db, tmp_path, monkeypatch, png(320, 180), name="ok404.png")
    assert (await image(db)).status_code == 200

    course = await db.get(Course, PLAIN)
    course.published = False
    db.add(course)
    await db.commit()
    assert (await image(db)).status_code == 404  # unpublished, even though cached
    course.published = True
    db.add(course)
    await db.delete(await db.get(MkaCourseDue, PLAIN))
    await db.commit()
    assert (await image(db)).status_code == 404  # no due date


@pytest.mark.parametrize("data,name", [(b"not an image", "broken.png"), (b"", "empty.png"),
                                       (png(8000, 8000, "1"), "huge.png")])
async def test_broken_or_oversized_image_is_404(db, world, tmp_path, monkeypatch, data, name):
    await thumbnail(db, tmp_path, monkeypatch, data, name=name)
    assert (await image(db)).status_code == 404


async def test_course_image_refuses_a_path_as_a_filename(db, world, tmp_path, monkeypatch):
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "secret.png").write_bytes(png(32, 18))
    await thumbnail(db, tmp_path, monkeypatch, png(32, 18), name="fine.png")
    course = await db.get(Course, PLAIN)
    course.thumbnail_image = "../../../../../secret.png"
    db.add(course)
    await db.commit()
    assert (await image(db)).status_code == 404


# --- the due date on the audience panel --------------------------------------------------------------------


async def put_due(db, uid, due_on, course="course_plain"):
    return await call(db, uid, "PUT", f"/{course}/audience/due", {"due_on": due_on}, base=AUD)


async def due_of(db, course_id=PLAIN):
    return (await db.execute(select(MkaCourseDue.due_on).where(MkaCourseDue.course_id == course_id))).scalar()


async def test_due_date_admin_only_and_required_only(db, world):
    from src.db.resource_authors import ResourceAuthor, ResourceAuthorshipEnum, ResourceAuthorshipStatusEnum

    db.add(ResourceAuthor(resource_uuid="course_plain", user_id=LEARNER, authorship=ResourceAuthorshipEnum.CREATOR,
                          authorship_status=ResourceAuthorshipStatusEnum.ACTIVE, creation_date="x", update_date="x"))
    await db.commit()
    for uid in (MAINT, LEARNER, HEAD, SADR):
        assert (await put_due(db, uid, "2027-03-01")).status_code == 403
    assert (await put_due(db, token(), "2027-03-01")).status_code == 403
    assert await due_of(db) == DUE

    r = await put_due(db, ADMIN, "2027-03-01")
    assert r.status_code == 200 and r.json() == {"due_on": "2027-03-01"}
    assert await due_of(db) == date(2027, 3, 1)

    async def got(uid):
        body = (await call(db, uid, "GET", "/course_plain/audience", base=AUD)).json()
        return body["due_on"], body["can_set_due"]

    assert await got(ADMIN) == ("2027-03-01", True)
    assert await got(LEARNER) == ("2027-03-01", False)  # a course author sees it read-only
    assert await got(MAINT) == ("2027-03-01", False)

    assert (await put_due(db, ADMIN, None)).json() == {"due_on": None}
    assert await due_of(db) is None
    assert (await put_due(db, ADMIN, "2027-03-01", course="course_tabligh")).status_code == 422  # no audience
    row = await db.get(MkaCourseAudience, PLAIN)
    row.mode = "optin"
    db.add(row)
    await db.commit()
    assert (await put_due(db, ADMIN, "2027-03-01")).status_code == 422
    assert await due_of(db) is None


@pytest.mark.parametrize("removal", ["optin", "delete"])
async def test_due_date_removed_with_audience(db, world, removal):
    if removal == "optin":
        r = await call(db, ADMIN, "PUT", "/course_plain/audience", {"audience": "everyone", "mode": "optin"}, base=AUD)
    else:
        r = await call(db, ADMIN, "DELETE", "/course_plain/audience", base=AUD)
    assert r.status_code == 200
    assert await due_of(db) is None and await due_of(db, SIGNOFF) == DUE


async def test_due_date_kept_when_audience_stays_required(db, world):
    r = await call(db, ADMIN, "PUT", "/course_plain/audience", {"audience": "officeholders", "mode": "required"}, base=AUD)
    assert r.status_code == 200 and await due_of(db) == DUE


# --- review round 1 ---------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def empty_image_cache():
    campaigns_image._cache.clear()
    getattr(campaigns_image, "_failures", {}).clear()


@pytest.fixture
def no_nul(db):
    """asyncpg refuses a NUL in a parameter (a 500); SQLite does not, so refuse it here."""
    engine = db.get_bind()
    engine = getattr(engine, "sync_engine", engine)

    def check(conn, cursor, statement, parameters, context, executemany):
        assert "\\x00" not in repr(parameters), "a NUL reached the database"

    event.listen(engine, "before_cursor_execute", check)
    yield
    event.remove(engine, "before_cursor_execute", check)


@pytest.mark.parametrize("bad", ["%00", "campaign_%00x", "a%20b", "a.b"])
async def test_bad_path_ids_are_404_and_never_reach_the_database(db, world, no_nul, bad):
    assert (await image(db, bad)).status_code == 404
    for method, path, body in (
        ("GET", f"/{bad}", None), ("GET", f"/{bad}/results", None), ("GET", f"/{bad}/results.csv", None),
        ("PUT", f"/{bad}", {**payload(), "version": 1}), ("POST", f"/{bad}/test", {}),
        ("POST", f"/{bad}/cancel", {"version": 1}),
    ):
        assert (await call(db, ADMIN, method, path, body)).status_code == 404, path
    assert (await call(db, ADMIN, "GET", f"/{bad}/audience", base=AUD)).status_code == 404
    assert (await put_due(db, ADMIN, "2027-03-01", course=bad)).status_code == 404


@pytest.mark.parametrize("bad", [
    {"name": "a\x00b"}, {"subject": "a\x00b"}, {"intro": "a\x00b"}, {"escalation_emails": ["a\x00@mkausa.org"]},
    {"people": {"departments": ["a\x00"]}}, {"department": "a\x00"},
])
async def test_nul_in_text_is_422(db, world, no_nul, bad):
    assert (await call(db, ADMIN, "POST", "/", payload(**bad))).status_code == 422
    assert (await call(db, ADMIN, "POST", "/preview", payload(**bad))).status_code == 422


async def test_nul_in_ids_and_notes_in_bodies(db, world, no_nul):
    camp = await create(db, HEAD)
    assert (await call(db, ADMIN, "POST", "/preview", payload(campaign_uuid="a\x00"))).status_code == 404
    pending = (await act(db, HEAD, camp, "submit")).json()
    assert (await act(db, ADMIN, pending, "return", note="a\x00")).status_code == 422


async def test_history_always_keeps_failures_and_reports_totals(db, world, monkeypatch):
    live = await launch(db, await create(db))
    monkeypatch.setattr(svc, "HISTORY_LIMIT", 2)
    for i, status in enumerate(["failed", "sent", "sent", "sent"]):
        db.add(MkaAutomationSendLog(
            org_id=1, kind="campaign", dedupe_key=f"k{i}", status=status, subject="s", to_email="t1@mkausa.org",
            intended_email="t1@mkausa.org", created_at=datetime(2027, 1, 6 + i, 12, 0)))
    await db.commit()
    got = (await call(db, ADMIN, "GET", f"/{live['campaign_uuid']}/results")).json()
    assert [(h["status"], h["created_at"][:10]) for h in got["history"]] == [
        ("sent", "2027-01-09"), ("sent", "2027-01-08"), ("failed", "2027-01-06")]
    assert got["history_totals"] == {"sent": 3, "failed": 1} and got["history_truncated"] is True
    monkeypatch.setattr(svc, "HISTORY_LIMIT", 500)
    got = (await call(db, ADMIN, "GET", f"/{live['campaign_uuid']}/results")).json()
    assert len(got["history"]) == 4 and got["history_truncated"] is False


async def test_unlaunched_history_totals_are_empty(db, world):
    camp = await create(db)
    got = (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}/results")).json()
    assert (got["history"], got["history_totals"], got["history_truncated"]) == ([], {}, False)


def lock_spy(monkeypatch, before=None):
    taken = []
    real = course_audience._course_lock

    @asynccontextmanager
    async def spy(db, course_id):
        async with real(db, course_id):
            taken.append(course_id)
            if before:
                await before(db)
            yield

    monkeypatch.setattr(course_audience, "_course_lock", spy)
    return taken


async def test_due_and_audience_removal_take_the_course_lock(db, world, monkeypatch):
    taken = lock_spy(monkeypatch)
    assert (await put_due(db, ADMIN, "2027-03-01")).status_code == 200
    assert (await call(db, ADMIN, "DELETE", "/course_plain/audience", base=AUD)).status_code == 200
    assert taken == [PLAIN, PLAIN]


async def test_due_put_rereads_the_audience_inside_the_lock(db, world, monkeypatch):
    await db.get(MkaCourseAudience, PLAIN)  # a stale copy in the session

    async def someone_else_switched_to_optin(session):
        await session.execute(update(MkaCourseAudience).where(MkaCourseAudience.course_id == PLAIN)
                              .values(mode="optin").execution_options(synchronize_session=False))

    lock_spy(monkeypatch, someone_else_switched_to_optin)
    assert (await put_due(db, ADMIN, "2027-03-01")).status_code == 422


async def test_due_date_is_at_most_three_years_ahead(db, world):
    assert (await put_due(db, ADMIN, "2030-01-05")).status_code == 200
    for far in ("2030-01-06", "9999-12-31"):
        assert (await put_due(db, ADMIN, far)).status_code == 422
    assert await due_of(db) == date(2030, 1, 5)


@pytest.mark.parametrize("schedule", ["ramp", "weekly", "once"])
async def test_a_far_due_date_already_stored_still_reads(db, world, schedule):
    live = await launch(db, await create(db, schedule=schedule))
    due = await db.get(MkaCourseDue, PLAIN)
    due.due_on = date.max
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    row.launched_on = date(2027, 1, 1)
    db.add(due)
    db.add(row)
    await db.commit()
    r = await call(db, ADMIN, "GET", f"/{live['campaign_uuid']}")
    assert r.status_code == 200
    assert r.json()["next_send"] == "2027-01-05"  # nobody has had it yet, so today's run catches them up


@pytest.mark.parametrize("status", ["finished", "cancelled"])
async def test_ended_campaigns_do_not_recompute_recipients(db, world, monkeypatch, status):
    camp = await create(db)
    row = (await db.execute(select(MkaCampaign))).scalars().one()
    row.status = status
    db.add(row)
    await db.commit()
    real = svc.load_people

    async def refuse(*args):
        raise AssertionError("recipients recomputed for an ended campaign")

    monkeypatch.setattr(svc, "load_people", refuse)
    detail = (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}")).json()
    (listed,) = (await call(db, ADMIN, "GET", "/")).json()["campaigns"]
    for got in (detail, listed):
        assert (got["audience_count"], got["to_email_count"], got["finished_count"]) == (None, None, None)
        assert got["courses"]
    monkeypatch.setattr(svc, "load_people", real)
    assert (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}/results")).json()["total"] == ALL_COUNT


async def test_no_site_address_still_previews_the_counts(db, world, monkeypatch, outbox):
    camp = await create(db)
    monkeypatch.setattr(svc, "site_url", lambda: None)
    r = await call(db, ADMIN, "POST", "/preview", payload())
    assert r.status_code == 200
    got = r.json()
    assert (got["audience_count"], got["to_email_count"]) == (ALL_COUNT, ALL_COUNT)
    assert got["sample_html"] is None and got["sample_subject"] is None and "site address" in got["message"]
    r = await call(db, ADMIN, "POST", f"/{camp['campaign_uuid']}/test", {})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_site" and r.json()["detail"]["message"]
    assert outbox == []


async def test_launch_and_resume_refuse_nobody(db, world):
    nobody = {"departments": ["tabligh"]}
    camp = await create(db, people=nobody)
    assert camp["audience_count"] == 0
    r = await act(db, ADMIN, camp, "launch", expected_count=0)
    assert (r.status_code, r.json()["detail"]) == (422, "Nobody matches this campaign.")

    live = await launch(db, await create(db))
    paused = (await act(db, ADMIN, live, "pause")).json()
    row = (await db.execute(select(MkaCampaign).where(MkaCampaign.campaign_uuid == live["campaign_uuid"]))).scalars().one()
    row.people = nobody
    db.add(row)
    await db.commit()
    r = await act(db, ADMIN, paused, "resume", expected_count=0)
    assert (r.status_code, r.json()["detail"]) == (422, "Nobody matches this campaign.")


async def finish(db, uid):
    await progress(db, 1, uid, PLAIN, [3001, 3002, 3003, 3004], "2027-01-04")


async def test_launch_checks_the_number_on_the_button(db, world):
    camp = await create(db)
    await finish(db, 60)  # the audience is the same, one person less to email
    r = await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT)
    detail = r.json()["detail"]
    assert r.status_code == 409 and detail["code"] == "count_changed"
    assert (detail["audience_count"], detail["to_email_count"]) == (ALL_COUNT, ALL_COUNT - 1)
    missing = await call(db, ADMIN, "POST", f"/{camp['campaign_uuid']}/launch",
                         {"version": camp["version"], "expected_count": ALL_COUNT})
    assert missing.status_code == 422
    r = await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT, expected_to_email=ALL_COUNT - 1)
    assert r.status_code == 200
    paused = (await act(db, ADMIN, r.json(), "pause")).json()
    r = await act(db, ADMIN, paused, "resume", expected_count=ALL_COUNT, expected_to_email=ALL_COUNT)
    assert r.status_code == 409 and r.json()["detail"]["to_email_count"] == ALL_COUNT - 1


async def test_launch_refuses_when_everyone_has_finished_but_resume_does_not(db, world):
    camp = await create(db)
    live = await launch(db, await create(db))
    paused = (await act(db, ADMIN, live, "pause")).json()
    for uid in (60, 61, 62, HEAD, MAINT_HEAD):
        await finish(db, uid)
    r = await act(db, ADMIN, camp, "launch", expected_count=ALL_COUNT, expected_to_email=0)
    assert (r.status_code, r.json()["detail"]) == (
        422, "Everyone has already finished, so there is nobody to email.")
    r = await act(db, ADMIN, paused, "resume", expected_count=ALL_COUNT, expected_to_email=0)
    assert r.status_code == 200 and r.json()["next_send"] is None


@pytest.mark.parametrize("state, on, recipient", [
    ("on", "1", None), ("test", "1", "secret.tester@mkausa.org"), ("off", "0", None),
    ("off", "0", "secret.tester@mkausa.org"), ("off", "1", "not an address"),
])
async def test_detail_says_whether_mail_is_on(db, world, monkeypatch, state, on, recipient):
    camp = await create(db)
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", on)
    if recipient:
        monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", recipient)
    r = await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}")
    assert r.json()["sending"] == state and "secret.tester" not in r.text


async def test_next_send_is_the_next_daily_run_that_mails_somebody(db, world, running, monkeypatch):
    camp = await create(db, schedule="once")

    def clock(day, hour):
        instant = datetime(2027, 1, day, hour, tzinfo=timezone.utc)
        monkeypatch.setattr(svc, "current_instant", lambda: instant)
        monkeypatch.setattr(campaign_run, "current_instant", lambda: instant)

    async def shown():
        one = (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}")).json()["next_send"]
        (listed,) = (await call(db, ADMIN, "GET", "/")).json()["campaigns"]
        assert listed["next_send"] == one
        return one

    clock(5, 17)  # after the 13:00 run
    assert (await launch(db, camp))["next_send"] == "2027-01-06"
    clock(6, 12)
    assert await shown() == "2027-01-06"
    clock(6, 13)
    with monkeypatch.context() as m:  # a test run covers nobody for real
        m.setenv("MKA_AUTOMATION_TEST_RECIPIENT", "tester@mkausa.org")
        await cron(db, "cron-for-tests", dry_run="false")
        assert await shown() is None
    assert await shown() == "2027-01-07"
    await cron(db, "cron-for-tests", dry_run="false")
    assert await shown() is None


async def test_next_send_after_everybody_is_covered(db, world, running, monkeypatch):
    live = await launch(db, await create(db, schedule="weekly"))
    assert live["next_send"] == "2027-01-05"
    await call(db, ADMIN, "POST", f"/{live['campaign_uuid']}/send-now", {})  # before the daily run
    assert (await call(db, ADMIN, "GET", f"/{live['campaign_uuid']}")).json()["next_send"] == "2027-01-12"


async def test_list_reads_todays_emails_once(db, world, monkeypatch):
    for _ in range(3):
        await launch(db, await create(db))
    real, calls = svc.campaign_emails_on, []

    async def counted(*args, **kw):
        calls.append(1)
        return await real(*args, **kw)

    monkeypatch.setattr(svc, "campaign_emails_on", counted)
    assert len((await call(db, ADMIN, "GET", "/")).json()["campaigns"]) == 3
    assert len(calls) == 1


# --- the run: cron call and Send now ---------------------------------------------------------------------------

RUN = "/api/v1/mka/automation/campaigns/run"
NOON = datetime(2027, 1, 5, 17, 0, tzinfo=timezone.utc)


@pytest.fixture
def running(monkeypatch, outbox):
    monkeypatch.setattr(campaign_run, "current_instant", lambda: NOON)
    monkeypatch.setenv("MKA_AUTOMATION_SEND_DELAY_SECONDS", "0")
    monkeypatch.setenv("MKA_AUTOMATION_CRON_SECRET", "cron-for-tests")
    return outbox


async def cron(db, secret=None, **params):
    headers = {"X-MKA-Cron-Secret": secret} if secret else {}
    async with client(db, AnonymousUser()) as c:
        return await c.post(RUN, params=params, headers=headers)


async def test_run_needs_cron_secret(db, world, running, monkeypatch):
    await launch(db, await create(db))
    assert (await cron(db, dry_run="false")).status_code == 401
    assert (await cron(db, "wrong", dry_run="false")).status_code == 401
    monkeypatch.delenv("MKA_AUTOMATION_CRON_SECRET")
    assert (await cron(db, "cron-for-tests", dry_run="false")).status_code == 503
    assert running == []


async def test_cron_run_previews_by_default_and_sends_when_told(db, world, running):
    await launch(db, await create(db))
    r = await cron(db, "cron-for-tests")
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert (r.json()["dry_run"], r.json()["would_send"], r.json()["sent"]) == (True, ALL_COUNT, 0) and running == []
    r = (await cron(db, "cron-for-tests", dry_run="false")).json()
    assert (r["sent"], r["remaining"]) == (ALL_COUNT, 0) and len(running) == ALL_COUNT
    assert "@" not in str(r)


async def test_send_now_sends_in_short_batches(db, world, running, monkeypatch):
    camp = await launch(db, await create(db))
    monkeypatch.setattr(campaign_run, "SEND_NOW_MAX_SENDS", 2)
    got = []
    for _ in range(4):
        r = await call(db, ADMIN, "POST", f"/{camp['campaign_uuid']}/send-now", {})
        assert r.status_code == 200, r.text
        got.append((r.json()["sent"], r.json()["remaining"]))
    assert got == [(2, 3), (2, 1), (1, 0), (0, 0)]
    assert len({m["to"] for m in running}) == len(running) == ALL_COUNT
    rows = (await call(db, ADMIN, "GET", f"/{camp['campaign_uuid']}/results")).json()
    assert rows["history_totals"] == {"sent": ALL_COUNT}


async def test_send_now_gives_each_call_a_short_budget(db, world, running, monkeypatch):
    camp = await launch(db, await create(db))
    monkeypatch.setenv("MKA_AUTOMATION_RUN_TIME_BUDGET_SECONDS", "3000")
    seen = []

    async def run_org(_db, _org_id, **kw):
        seen.append(kw)
        return {"sent": 0}

    monkeypatch.setattr(campaign_run, "run_org", run_org)
    await call(db, ADMIN, "POST", f"/{camp['campaign_uuid']}/send-now", {})
    (kw,) = seen
    assert kw["budget"].time_budget_seconds <= 20 and kw["budget"].max_sends <= 40
    assert kw["only_campaign_id"] and kw["dry_run"] is False


async def test_send_now_rules(db, world, running, monkeypatch):
    camp = await create(db, HEAD)
    path = f"/{camp['campaign_uuid']}/send-now"
    for who in (HEAD, SADR, MOTAMID, MAINT, LEARNER, token()):
        assert (await call(db, who, "POST", path, {})).status_code == 403
    for bad in ("/nope/send-now", "/campaign_%00/send-now"):
        assert (await call(db, ADMIN, "POST", bad, {})).status_code == 404
    r = await call(db, ADMIN, "POST", path, {})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "bad_status" and r.json()["detail"]["message"]
    await launch(db, camp)
    for name in ("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "MKA_AUTOMATION_ENABLED"):
        with monkeypatch.context() as m:
            m.delenv(name)
            r = await call(db, ADMIN, "POST", path, {})
            assert r.status_code == 409 and r.json()["detail"]["code"] == "sending_off"
    with monkeypatch.context() as m:
        m.setattr(svc, "site_url", lambda: None)
        assert (await call(db, ADMIN, "POST", path, {})).json()["detail"]["code"] == "no_site"
    assert running == []
