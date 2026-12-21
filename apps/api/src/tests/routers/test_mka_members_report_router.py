"""MKA fork: GET /mka/members/report and GET/PUT /mka/members/courses (member roster, Task 7). Synthetic data only."""

from datetime import datetime
from unittest.mock import patch

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from src.db.api_tokens import APIToken
from src.db.mka_member import MkaMemberAudit, MkaMemberCourse, MkaMemberViewAudit
from src.db.organization_config import OrganizationConfig
from src.db.roles import Role, RoleTypeEnum
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.tests.routers.mka_compliance_world import add_course
from src.services.api_tokens.api_tokens import generate_api_token
from src.tests.routers.test_mka_members_import_router import RESOURCES, _app, session_client, token_client
from src.tests.services.mka.test_member_reports import add_members, member_values

ROUTER_SCOPE_PATCH = "src.routers.mka_members.resolve_scope"
BASE = "/api/v1/mka/members"


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    db.add(Role(id=2, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_maint",
                rights={}, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    await add_course(db, org.id, 1, "course_one", "One", 2, base=100)
    await add_course(db, org.id, 2, "course_two", "Two", 2, base=200)
    db.add(MkaMemberCourse(org_id=org.id, course_id=1, department="tabligh"))
    await db.commit()
    await add_members(db, [member_values(org.id, 1), member_values(org.id, 2, majlis="Boston", region="Northeast")])


def fake_scopes(by_user: dict):
    async def fake(request, user, org_id, org_slug, db):
        return by_user[user.id] if user.id in by_user else await real_resolve_scope(request, user, org_id, org_slug, db)
    return fake


async def call(db, uid, method, path, scopes=None, **kw):
    with patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes(scopes or {})):
        async with session_client(db, uid) as c:
            return await getattr(c, method)(f"{BASE}{path}", **kw)


def report(org, uuid="course_one"):
    return f"/report?org_slug={org.slug}&course_uuid={uuid}"


async def test_report_admin_gets_first_name_and_amc_rows(db, org, admin_user):
    r = await call(db, admin_user.id, "get", report(org))
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    body = r.json()
    assert body["rollup"]["overall"]["total"] == 2 and body["course"]["course_uuid"] == "course_one"
    assert {frozenset(row) for row in body["rows"]} == {frozenset({"member_id", "state", "steps_done", "steps_total", "majlis", "region", "first_name", "amc_id"})}
    assert len(body["lessons"]) == 2 and "last_name" not in r.text and "example.invalid" not in r.text


async def test_a_lock_conflict_during_auto_confirm_does_not_break_the_report(db, org, admin_user):
    """The skipped auto-confirm rolls the session back (expiring the loaded course): the report must still answer."""
    from src.routers import mka_members as R

    async def conflict(session, org_id):
        await session.rollback()
        return 0

    with patch.object(R.queue, "confirm_stale_provisional_safely", conflict):
        r = await call(db, admin_user.id, "get", report(org))
    assert r.status_code == 200 and r.json()["course"]["course_uuid"] == "course_one"


async def test_report_qaid_gets_rows_only_inside_scope(db, org, admin_user, regular_user):
    qaid = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="majlis", filter_value="Boston")}
    body = (await call(db, regular_user.id, "get", report(org), qaid)).json()
    assert [row["majlis"] for row in body["rows"]] == ["Boston"]
    assert {"last_name", "email", "claimed", "amc_id"} <= set(body["rows"][0]) and "user_id" not in body["rows"][0]


async def test_report_department_scope(db, org, regular_user):
    dept = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="department", filter_value="tabligh")}
    ok = await call(db, regular_user.id, "get", report(org), dept)
    assert ok.status_code == 200 and len(ok.json()["rows"]) == 2 and "last_name" not in ok.text
    db_course = await call(db, regular_user.id, "get", report(org, "course_two"), dept)
    assert db_course.status_code == 404  # not member-wide at all


async def test_report_refusals(db, org, admin_user, regular_user):
    # a plain org member (no attributes, no authored course) resolves to scope "none"
    assert (await call(db, regular_user.id, "get", report(org))).status_code == 403
    assert (await call(db, admin_user.id, "get", report(org, "course_two"))).status_code == 404
    dept = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="department", filter_value="maal")}
    assert (await call(db, regular_user.id, "get", report(org), dept)).status_code == 403


async def test_courses_admin_only(db, org, admin_user, regular_user):
    assert (await call(db, regular_user.id, "get", f"/courses?org_slug={org.slug}")).status_code == 403
    assert (await call(db, regular_user.id, "put", f"/courses?org_slug={org.slug}", json=[])).status_code == 403
    listed = (await call(db, admin_user.id, "get", f"/courses?org_slug={org.slug}")).json()
    assert listed == [{"course_uuid": "course_one", "name": "One", "department": "tabligh"}]


async def test_courses_put_replaces_list(db, org, admin_user):
    body = [{"course_uuid": "course_two", "department": " maal "}, {"course_uuid": "one", "department": None}]
    r = await call(db, admin_user.id, "put", f"/courses?org_slug={org.slug}", json=body)
    assert r.status_code == 200
    assert {(c["course_uuid"], c["department"]) for c in r.json()} == {("course_two", "maal"), ("course_one", None)}
    audit = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "member_courses_set"))).scalars().all()
    assert len(audit) == 1
    assert (await call(db, admin_user.id, "put", f"/courses?org_slug={org.slug}", json=[])).json() == []


async def test_courses_put_rejects_foreign_or_duplicate_course_and_writes_nothing(db, org, other_org, admin_user):
    await add_course(db, other_org.id, 3, "course_foreign", "Foreign", 1, base=300)
    r = await call(db, admin_user.id, "put", f"/courses?org_slug={org.slug}", json=[{"course_uuid": "course_two"}, {"course_uuid": "course_foreign"}])
    assert r.status_code == 404
    r = await call(db, admin_user.id, "put", f"/courses?org_slug={org.slug}", json=[{"course_uuid": "course_two"}, {"course_uuid": "two"}])
    assert r.status_code == 422
    listed = (await call(db, admin_user.id, "get", f"/courses?org_slug={org.slug}")).json()
    assert [c["course_uuid"] for c in listed] == ["course_one"]


async def test_report_courses_follow_scope(db, org, admin_user, regular_user):
    url = f"/report/courses?org_slug={org.slug}"
    assert [c["course_uuid"] for c in (await call(db, admin_user.id, "get", url)).json()] == ["course_one"]
    for value, expected in (("tabligh", ["course_one"]), ("maal", [])):
        dept = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="department", filter_value=value)}
        assert [c["course_uuid"] for c in (await call(db, regular_user.id, "get", url, dept)).json()] == expected
    assert (await call(db, regular_user.id, "get", url)).status_code == 403


async def test_report_auto_confirms_stale_provisional_links_and_counts_unconfirmed(db, org, admin_user):
    from datetime import timedelta

    from src.db.mka_member import MkaMember, utcnow
    from src.tests.routers.mka_compliance_world import add_user

    for uid in (21, 22):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await add_members(db, [member_values(org.id, 3, user_id=21, link_status="provisional"),
                           member_values(org.id, 4, user_id=22, link_status="provisional")])
    old, young = (await db.execute(select(MkaMember).where(MkaMember.amc_id.in_(["AMC0003", "AMC0004"])).order_by(MkaMember.amc_id))).scalars().all()
    old.provisional_until, young.provisional_until = utcnow() - timedelta(days=1), utcnow() + timedelta(days=3)
    old.owner_notice = young.owner_notice = "sent"  # M2: the clock only confirms a link whose owner was told
    await db.commit()
    body = (await call(db, admin_user.id, "get", report(org))).json()
    assert body["rollup"]["overall"]["claimed"] == 2 and body["rollup"]["overall"]["unconfirmed"] == 1  # the old one is hard now
    assert [a.action for a in (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "auto_confirmed"))).scalars().all()] == ["auto_confirmed"]


async def _token(db, org, uuid, rights):
    full, prefix, hashed = generate_api_token()
    db.add(APIToken(name=uuid, token_uuid=uuid, token_prefix=prefix, token_hash=hashed, org_id=org.id, created_by_user_id=1,
                    rights=rights, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return AsyncClient(transport=ASGITransport(app=_app(db)), base_url="http://t", headers={"Authorization": f"Bearer {full}"})


async def test_token_gets_rollups_only_and_no_view_audit_row(db, org):
    c = await token_client(db, org, update=False)  # a Read-only token
    r = await c.get(f"{BASE}{report(org)}")
    assert r.status_code == 200
    body = r.json()
    assert "rows" not in body and body["rollup"]["overall"]["total"] == 2 and len(body["lessons"]) == 2
    assert {m["majlis"] for m in body["rollup"]["by_majlis"]} == {"Dallas", "Boston"}
    dumped = json.dumps(body)
    for needle in ("F1", "F2", "AMC000", "example.invalid", "first_name", "last_name", "last_initial", "amc_id", "email", "user_id", "sf_contact_id"):
        assert needle not in dumped
    assert (await c.get(f"{BASE}/report/courses?org_slug={org.slug}")).status_code == 200
    assert (await db.execute(select(MkaMemberViewAudit))).scalars().all() == []  # nothing identifying was served: no audit row


async def test_token_report_refusals_and_queue_stays_closed(db, org, other_org):
    c = await token_client(db, org, update=True)
    assert (await c.get(f"{BASE}?org_slug={org.slug}&state=unclaimed")).status_code == 403
    assert (await c.put(f"{BASE}/courses?org_slug={org.slug}", json=[])).status_code == 403
    assert (await c.post(f"{BASE}/1/link?org_slug={org.slug}", json={"user_id": 1})).status_code in (403, 404, 422)
    assert (await c.get(f"{BASE}{report(org, 'course_two')}")).status_code == 404  # not member-wide: same as for humans
    # another org's token cannot read this org's report
    db.add(OrganizationConfig(org_id=other_org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    theirs = await _token(db, other_org, "apitoken_other", {r: {"action_read": True} for r in RESOURCES})
    assert (await theirs.get(f"{BASE}{report(org)}")).status_code in (401, 403, 404)  # refused by the token auth layer
    # a token without read rights
    weak = await _token(db, org, "apitoken_weak", {"courses": {"action_update": True}})
    assert (await weak.get(f"{BASE}{report(org)}")).status_code == 403
    assert (await weak.get(f"{BASE}/report/courses?org_slug={org.slug}")).status_code == 403


async def test_token_report_does_not_auto_confirm_stale_links_but_admin_does(db, org, admin_user):
    from unittest.mock import AsyncMock

    import src.routers.mka_members as R

    c = await token_client(db, org, update=False)
    spy = AsyncMock(return_value=0)
    with patch.object(R.queue, "confirm_stale_provisional_safely", spy):
        assert (await c.get(f"{BASE}{report(org)}")).status_code == 200
        spy.assert_not_called()  # a token read never writes
        assert (await call(db, admin_user.id, "get", report(org))).status_code == 200
        spy.assert_awaited_once()
