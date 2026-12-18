"""MKA fork: POST /mka/members/{id}/claim-link and POST /mka/members/claim/redeem."""

from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.db.organization_config import OrganizationConfig
from src.db.roles import Role, RoleTypeEnum
from src.db.user_organizations import UserOrganization
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.tests.routers.test_mka_members_import_router import session_client
from src.tests.services.mka.test_member_claim_token import mk_member, mk_user

SCOPE_PATCH = "src.services.mka.member_claim_token.resolve_scope"
ROUTER_SCOPE_PATCH = "src.routers.mka_members.resolve_scope"
RL_PATCH = "src.services.mka.member_claim_token.check_rate_limit"
BASE = "/api/v1/mka/members"


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user, monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    with patch(RL_PATCH, return_value=(True, 1, 60)):
        yield


def fake_scopes(by_user: dict):
    """Patched resolve_scope: the given Scope for listed users, the real resolver for the rest."""
    async def fake(request, user, org_id, org_slug, db):
        if user.id in by_user:
            return by_user[user.id]
        return await real_resolve_scope(request, user, org_id, org_slug, db)
    return fake


def qaid(org_id, uid, field="majlis", value="Dallas"):
    return Scope("filtered", org_id, "attribute_filter", uid, filter_field=field, filter_value=value)


async def post_mint(db, uid, member_id, scopes=None):
    scopes = scopes or {}
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes)), patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes(scopes)):
        async with session_client(db, uid) as c:
            return await c.post(f"{BASE}/{member_id}/claim-link")


async def test_mint_requires_scope(db, org, admin_user, regular_user, user_role):
    m = await mk_member(db, org.id, majlis="Dallas", region="Gulf")
    db.add(Role(id=2, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_maint",
                rights={}, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    maint = await mk_user(db, org.id, 10, role_id=2)
    other_qaid = await mk_user(db, org.id, 11)
    dept = await mk_user(db, org.id, 12)
    region_qaid = await mk_user(db, org.id, 13)
    scopes = {
        other_qaid.id: qaid(org.id, other_qaid.id, "majlis", "Austin"),
        dept.id: qaid(org.id, dept.id, "department", "tabligh"),
        region_qaid.id: qaid(org.id, region_qaid.id, "region", "Gulf"),
    }
    assert (await post_mint(db, other_qaid.id, m.id, scopes)).status_code == 403
    assert (await post_mint(db, maint.id, m.id, scopes)).status_code == 403
    assert (await post_mint(db, dept.id, m.id, scopes)).status_code == 403
    assert (await post_mint(db, regular_user.id, m.id, scopes)).status_code == 403
    assert (await post_mint(db, admin_user.id, 9999, scopes)).status_code == 403  # unknown member
    r = await post_mint(db, region_qaid.id, m.id, scopes)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    body = r.json()
    assert "/mka/claim?token=" in body["url"] and body["expires_at"]
    assert (await post_mint(db, admin_user.id, m.id, scopes)).status_code == 200


async def test_mint_503_without_secret(db, org, admin_user, monkeypatch):
    m = await mk_member(db, org.id)
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "")
    r = await post_mint(db, admin_user.id, m.id)
    assert r.status_code == 503
    assert "token=" not in r.text


async def test_mint_linked_member_409(db, org, admin_user):
    u = await mk_user(db, org.id, 20)
    m = await mk_member(db, org.id)
    m.user_id = u.id
    await db.commit()
    assert (await post_mint(db, admin_user.id, m.id)).status_code == 409


async def redeem(db, uid, token, scopes=None):
    scopes = scopes or {}
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes)):
        async with session_client(db, uid) as c:
            return await c.post(f"{BASE}/claim/redeem", json={"token": token})


async def test_end_to_end_mint_and_redeem_is_always_submitted(db, org, admin_user):
    m = await mk_member(db, org.id)
    recipient = await mk_user(db, org.id, 30)
    r = await post_mint(db, admin_user.id, m.id)
    token = r.json()["url"].split("token=")[1]
    ok = await redeem(db, recipient.id, token)
    again = await redeem(db, recipient.id, token)
    junk = await redeem(db, recipient.id, "junk")
    for resp in (ok, again, junk):
        assert resp.status_code == 200 and resp.json() == {"status": "submitted"}
    assert ok.text == again.text == junk.text
    await db.refresh(m)
    assert m.user_id == recipient.id and m.claim_method == "claim_link"


async def test_redeem_unverified_looks_the_same_and_links_nothing(db, org, admin_user):
    m = await mk_member(db, org.id)
    recipient = await mk_user(db, org.id, 31, verified=False)
    token = (await post_mint(db, admin_user.id, m.id)).json()["url"].split("token=")[1]
    r = await redeem(db, recipient.id, token)
    assert r.json() == {"status": "submitted"}
    await db.refresh(m)
    assert m.user_id is None


async def test_redeem_rate_limited_does_nothing_but_looks_the_same(db, org, admin_user):
    m = await mk_member(db, org.id)
    recipient = await mk_user(db, org.id, 32)
    token = (await post_mint(db, admin_user.id, m.id)).json()["url"].split("token=")[1]
    with patch(RL_PATCH, return_value=(False, 99, 60)):
        r = await redeem(db, recipient.id, token)
    assert r.json() == {"status": "submitted"}
    await db.refresh(m)
    assert m.user_id is None
    with patch(RL_PATCH, side_effect=RuntimeError("redis down")):  # fails closed
        assert (await redeem(db, recipient.id, token)).json() == {"status": "submitted"}
    await db.refresh(m)
    assert m.user_id is None


async def test_maintainer_minter_loses_power_before_redeem(db, org, admin_user):
    """A link minted by an admin who is later demoted to maintainer no longer redeems."""
    m = await mk_member(db, org.id)
    recipient = await mk_user(db, org.id, 33)
    token = (await post_mint(db, admin_user.id, m.id)).json()["url"].split("token=")[1]
    db.add(Role(id=2, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_maint",
                rights={}, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    uo = (await db.execute(select(UserOrganization).where(UserOrganization.user_id == admin_user.id))).scalars().one()
    uo.role_id = 2
    await db.commit()
    assert (await redeem(db, recipient.id, token)).json() == {"status": "submitted"}
    await db.refresh(m)
    assert m.user_id is None


async def post_revoke(db, uid, member_id, scopes=None):
    scopes = scopes or {}
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes)), patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes(scopes)):
        async with session_client(db, uid) as c:
            return await c.post(f"{BASE}/{member_id}/claim-link/revoke")


async def test_revoke_kills_open_links_for_an_admin_and_an_in_scope_qaid_only(db, org, admin_user, regular_user):
    from src.db.mka_member import MkaMemberAudit

    m = await mk_member(db, org.id, majlis="Dallas", region="Gulf")
    recipient = await mk_user(db, org.id, 30)
    in_scope = await mk_user(db, org.id, 31)
    out_of_scope = await mk_user(db, org.id, 32)
    scopes = {in_scope.id: qaid(org.id, in_scope.id), out_of_scope.id: qaid(org.id, out_of_scope.id, "majlis", "Austin")}
    token = (await post_mint(db, admin_user.id, m.id, scopes)).json()["url"].split("token=")[1]

    for uid in (out_of_scope.id, regular_user.id):  # outside the scope / no scope: 403, nothing revoked
        assert (await post_revoke(db, uid, m.id, scopes)).status_code == 403
    assert (await post_revoke(db, admin_user.id, 9999, scopes)).status_code == 403  # unknown member: same answer

    r = await post_revoke(db, in_scope.id, m.id, scopes)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    assert r.json() == {"revoked": 1}
    assert (await post_revoke(db, admin_user.id, m.id, scopes)).json() == {"revoked": 0}

    await redeem(db, recipient.id, token, scopes)  # the revoked link no longer links anyone
    await db.refresh(m)
    assert m.user_id is None
    rows = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "claim_link_revoked"))).scalars().all()
    assert [(a.actor_user_id, a.member_id) for a in rows] == [(in_scope.id, m.id)]
