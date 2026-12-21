"""M5 (owner decision 2026-12-18): whole-roster ("national tier") reports and department-goals access go to org admins
and the national Sadr / Motamid / Aitmad offices ONLY. Org maintainers and custom roles carrying
``organizations.action_update`` no longer get it. Department heads keep their own department. Synthetic data only."""

from datetime import datetime

import pytest

from src.db.roles import Role, RoleTypeEnum
from src.tests.security_mka.conftest import members, mk_user, officeholder, session_client

GOALS_BASE = "/api/v1/mka/goals"
CUSTOM_ROLE_ID = 77


@pytest.fixture
async def national(db, world):
    """A custom-role holder with ``organizations.action_update`` plus national Aitmad / Motamid offices."""
    db.add(Role(id=CUSTOM_ROLE_ID, name="Custom", org_id=world.org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION,
                role_uuid="role_sec_custom", rights={"organizations": {"action_update": True}},
                creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return {
        "custom": await mk_user(db, world.org.id, 30, "Customprobe", role_id=CUSTOM_ROLE_ID),
        "aitmad": await officeholder(db, world.org.id, 31, "aitmad.national", level="national", role="aitmad",
                                     department="aitmad"),
        "motamid": await officeholder(db, world.org.id, 32, "motamid.national", level="national", role="motamid"),
    }


async def goals(db, uid, method, path, **kw):
    async with session_client(db, uid) as c:
        return await getattr(c, method)(f"{GOALS_BASE}{path}", **kw)


def report_path(world):
    return f"/report?org_slug={world.org.slug}&course_uuid=course_sec_general"


@pytest.mark.parametrize("who", ["maintainer", "maintainer_qaid", "custom"])
async def test_maintainer_and_custom_role_get_403_on_the_whole_roster_report(db, world, national, who):
    uid = national["custom"].id if who == "custom" else world.uid(who)
    assert (await members(db, uid, "get", report_path(world))).status_code == 403
    assert (await members(db, uid, "get", f"/report/courses?org_slug={world.org.slug}")).status_code == 403


@pytest.mark.parametrize("who", ["admin", "national_sadr", "aitmad", "motamid"])
async def test_admin_and_national_offices_still_read_the_whole_roster_report(db, world, national, who):
    uid = {"admin": world.admin.id, "national_sadr": world.uid("national_sadr"),
           "aitmad": national["aitmad"].id, "motamid": national["motamid"].id}[who]
    r = await members(db, uid, "get", report_path(world))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("who", ["maintainer", "maintainer_qaid", "custom"])
async def test_maintainer_and_custom_role_get_403_on_goals_read_and_write(db, world, national, who):
    uid = national["custom"].id if who == "custom" else world.uid(who)
    assert (await goals(db, uid, "get", f"/departments?org_slug={world.org.slug}")).status_code == 403
    created = await goals(db, uid, "post", f"/programs?org_slug={world.org.slug}",
                          json={"department": "tabligh", "name": "X", "term": "2026-27", "course_ids": [1]})
    assert created.status_code == 403, created.text
    edited = await goals(db, uid, "patch", f"/programs/program_nope?org_slug={world.org.slug}", json={"name": "Y"})
    assert edited.status_code == 403
    deleted = await goals(db, uid, "delete", f"/programs/program_nope?org_slug={world.org.slug}")
    assert deleted.status_code == 403


@pytest.mark.parametrize("who", ["admin", "national_sadr", "aitmad", "motamid"])
async def test_admin_and_national_offices_still_reach_goals(db, world, national, who):
    uid = {"admin": world.admin.id, "national_sadr": world.uid("national_sadr"),
           "aitmad": national["aitmad"].id, "motamid": national["motamid"].id}[who]
    assert (await goals(db, uid, "get", f"/departments?org_slug={world.org.slug}")).status_code == 200


async def test_a_department_head_keeps_their_own_department(db, world):
    uid = world.uid("mohtamim_tabligh")
    assert (await goals(db, uid, "get", f"/departments?org_slug={world.org.slug}")).status_code == 200
    r = await members(db, uid, "get", f"/report?org_slug={world.org.slug}&course_uuid=course_sec_tabligh")
    assert r.status_code == 200, r.text


# --- m8 (owner decision): org API tokens lose the national tier ------------------------------------------------------


@pytest.mark.parametrize("update", [False, True])
async def test_an_api_token_gets_rollups_only_from_the_roster_report(db, world, update):
    """Owner decision 2026-12-20 (supersedes m8 for reads): rollups and lessons, never rows or identity."""
    from src.tests.security_mka.conftest import token_client

    async with await token_client(db, world.org.id, update=update, name=f"rep{int(update)}") as c:
        r = await c.get(f"/api/v1/mka/members{report_path(world)}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert "rows" not in body and body["rollup"]["overall"]["total"] > 0 and "lessons" in body
        for key in ("first_name", "last_name", "last_initial", "amc_id", "email", "user_id", "sf_contact_id"):
            assert f'"{key}"' not in r.text, key
        assert (await c.get(f"/api/v1/mka/members/report/courses?org_slug={world.org.slug}")).status_code == 200
        assert (await c.get(f"/api/v1/mka/members?org_slug={world.org.slug}&state=unclaimed")).status_code == 403  # queue stays closed


@pytest.mark.parametrize("update", [False, True])
async def test_an_api_token_gets_403_on_goals_read_and_write(db, world, update):
    from src.tests.security_mka.conftest import token_client

    org = world.org.slug
    async with await token_client(db, world.org.id, update=update, name=f"goal{int(update)}") as c:
        assert (await c.get(f"{GOALS_BASE}/departments?org_slug={org}")).status_code == 403
        made = await c.post(f"{GOALS_BASE}/programs?org_slug={org}",
                            json={"department": "tabligh", "name": "X", "term": "2026-27", "course_ids": [1]})
        assert made.status_code == 403, made.text
        assert (await c.patch(f"{GOALS_BASE}/programs/program_nope?org_slug={org}", json={"name": "Y"})).status_code == 403
        assert (await c.delete(f"{GOALS_BASE}/programs/program_nope?org_slug={org}")).status_code == 403
