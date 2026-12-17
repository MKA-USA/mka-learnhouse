"""MKA fork: every roster identity read (queue list, member report) writes exactly one PII-free view-audit row."""

from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMemberViewAudit
from src.db.organization_config import OrganizationConfig
from src.db.roles import Role, RoleTypeEnum
from src.services.mka import member_view_audit as va
from src.services.mka.compliance_scope import Scope
from src.tests.routers.mka_compliance_world import add_course
from src.tests.routers.test_mka_members_import_router import session_client, token_client
from src.tests.routers.test_mka_members_report_router import fake_scopes, report
from src.tests.services.mka.test_member_reports import add_members, member_values
from src.db.mka_member import MkaMemberCourse

BASE = "/api/v1/mka/members"
SCOPE_PATCH = "src.routers.mka_members.resolve_scope"
PII = ("F1", "L1", "AMC0001", "m1@example.invalid", "F2", "L2", "AMC0002", "m2@example.invalid")


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    db.add(Role(id=2, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_maint",
                rights={}, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    await add_course(db, org.id, 1, "course_one", "One", 2, base=100)
    db.add(MkaMemberCourse(org_id=org.id, course_id=1, department=None))
    await db.commit()
    await add_members(db, [member_values(org.id, 1), member_values(org.id, 2, majlis="Boston", region="Northeast")])


async def rows(db):
    return (await db.execute(select(MkaMemberViewAudit).order_by(MkaMemberViewAudit.id))).scalars().all()


async def get(db, uid, path, scopes=None):
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes or {})):
        async with session_client(db, uid) as c:
            return await c.get(f"{BASE}{path}")


def assert_no_pii(row):
    blob = " ".join(str(v) for v in vars(row).values())
    for secret in PII:
        assert secret not in blob, secret


async def test_report_admin_writes_one_admin_tier_row(db, org, admin_user):
    r = await get(db, admin_user.id, report(org))
    assert r.status_code == 200
    (row,) = await rows(db)
    assert (row.action, row.tier, row.scope, row.row_count, row.org_id, row.actor_user_id) == (
        "view_report", "admin", "all", 2, org.id, admin_user.id)
    assert row.filters == "course=course_one" and row.created_at is not None
    assert_no_pii(row)


async def test_report_majlis_and_region_tiers_count_only_served_rows(db, org, regular_user):
    maj = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="majlis", filter_value="Boston")}
    assert (await get(db, regular_user.id, report(org), maj)).status_code == 200
    reg = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="region", filter_value="Gulf")}
    assert (await get(db, regular_user.id, report(org), reg)).status_code == 200
    first, second = await rows(db)
    assert (first.tier, first.scope, first.row_count) == ("majlis", "majlis=Boston", 1)
    assert (second.tier, second.scope, second.row_count) == ("region", "region=Gulf", 1)
    for r in (first, second):
        assert_no_pii(r)


async def test_report_token_is_logged_with_zero_rows(db, org):
    async with await token_client(db, org, update=False) as c:
        r = await c.get(f"{BASE}{report(org)}")
    assert r.status_code == 200 and "rows" not in r.json()
    (row,) = await rows(db)
    assert (row.tier, row.row_count, row.actor_user_id, row.action) == ("token", 0, None, "view_report")


async def test_queue_list_writes_one_row_with_state_filter(db, org, admin_user):
    r = await get(db, admin_user.id, f"?org_slug={org.slug}&state=unclaimed")
    assert r.status_code == 200
    (row,) = await rows(db)
    assert (row.action, row.tier, row.filters, row.row_count) == ("view_queue", "admin", "state=unclaimed", len(r.json()))
    assert row.row_count == 2
    assert_no_pii(row)


async def test_refused_reads_write_no_row(db, org, regular_user):
    assert (await get(db, regular_user.id, report(org))).status_code == 403
    assert (await get(db, regular_user.id, f"?org_slug={org.slug}&state=unclaimed")).status_code == 403
    assert await rows(db) == []


async def test_full_pii_tier_fails_closed_without_leaking(db, org, regular_user):
    maj = {regular_user.id: Scope("filtered", org.id, "attribute_filter", regular_user.id, filter_field="majlis", filter_value="Boston")}
    def boom(*a, **k):
        raise RuntimeError("db down F1 AMC0001")
    with patch.object(va.MkaMemberViewAudit, "__init__", side_effect=boom):
        r = await get(db, regular_user.id, report(org), maj)
    assert r.status_code == 503 and r.json() == {"detail": "Audit unavailable"}
    for secret in PII:
        assert secret not in r.text


async def test_admin_report_fails_open(db, org, admin_user):
    def boom(*a, **k):
        raise RuntimeError("db down F1 AMC0001")
    with patch.object(va.MkaMemberViewAudit, "__init__", side_effect=boom):
        r = await get(db, admin_user.id, report(org))
    assert r.status_code == 200


async def test_admin_queue_fails_closed_without_leaking(db, org, admin_user):
    def boom(*a, **k):
        raise RuntimeError("db down F1 AMC0001")
    with patch.object(va.MkaMemberViewAudit, "__init__", side_effect=boom):
        q = await get(db, admin_user.id, f"?org_slug={org.slug}&state=all")
    assert q.status_code == 503 and q.json() == {"detail": "Audit unavailable"}
    for secret in PII:
        assert secret not in q.text


async def test_redacted_tier_fails_open_and_logs_ids_only(db, org, regular_user, caplog):
    nat = {regular_user.id: Scope("all", org.id, "org_update_right", regular_user.id)}
    def boom(*a, **k):
        raise RuntimeError("db down F1 AMC0001")
    with patch.object(va.MkaMemberViewAudit, "__init__", side_effect=boom), caplog.at_level("WARNING"):
        r = await get(db, regular_user.id, report(org), nat)
    assert r.status_code == 200 and len(r.json()["rows"]) == 2
    warning = " ".join(rec.getMessage() for rec in caplog.records if "view audit" in rec.getMessage())
    assert "tier=national" in warning and "RuntimeError" in warning
    for secret in PII:
        assert secret not in warning
    assert await rows(db) == []


def test_tier_mapping():
    s = lambda *a, **k: Scope(*a, **k)  # noqa: E731
    assert va.serving_tier(s("all", 1, "token")) == "token"
    assert va.serving_tier(s("all", 1, "superadmin", 1)) == "admin"
    assert va.serving_tier(s("all", 1, "attributes", 1)) == "national"
    assert va.serving_tier(s("filtered", 1, "attribute_filter", 1, filter_field="department", filter_value="x")) == "national"
