"""MKA fork: the Qaid approval queue, the unclaimed list and the admin link / unlink endpoints (Task 6)."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.organization_config import OrganizationConfig
from src.db.roles import Role, RoleTypeEnum
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.services.mka.member_claim import _add_pending
from src.tests.routers.test_mka_members_import_router import session_client
from src.tests.services.mka.test_member_claim_token import mk_member, mk_user

ROUTER_SCOPE_PATCH = "src.routers.mka_members.resolve_scope"
BASE = "/api/v1/mka/members"


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    db.add(Role(id=2, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_maint",
                rights={}, creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()


def qaid(org_id, uid, field="majlis", value="Dallas"):
    return Scope("filtered", org_id, "attribute_filter", uid, filter_field=field, filter_value=value)


def fake_scopes(by_user: dict):
    async def fake(request, user, org_id, org_slug, db):
        if user.id in by_user:
            return by_user[user.id]
        return await real_resolve_scope(request, user, org_id, org_slug, db)
    return fake


async def call(db, uid, method, path, scopes=None, **kw):
    with patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes(scopes or {})):
        async with session_client(db, uid) as c:
            return await getattr(c, method)(f"{BASE}{path}", **kw)


async def pending(db, org, member, user, age_days=0, reason="x"):
    assert await _add_pending(db, org_id=org.id, member_id=member.id, user_id=user.id, source="signup_amc", reason=reason)
    await db.commit()
    claim = (await db.execute(select(MkaMemberClaim).where(
        MkaMemberClaim.member_id == member.id, MkaMemberClaim.user_id == user.id))).scalars().one()
    if age_days:
        claim.created_at = utcnow() - timedelta(days=age_days)
        await db.commit()
    return claim


async def audits(db, action):
    return (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == action))).scalars().all()


async def test_list_filtered_by_scope(db, org, admin_user, regular_user):
    dallas = await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf")
    austin = await mk_member(db, org.id, 2, majlis="Austin", region="Gulf")
    boston = await mk_member(db, org.id, 3, majlis="Boston", region="Northeast")
    claimant = await mk_user(db, org.id, 40)
    await pending(db, org, boston, claimant)
    q_majlis, q_region, q_other = [await mk_user(db, org.id, n) for n in (41, 42, 43)]
    scopes = {
        q_majlis.id: qaid(org.id, q_majlis.id, "majlis", "dallas"),   # case-insensitive, like every scope check
        q_region.id: qaid(org.id, q_region.id, "region", "Gulf"),
        q_other.id: qaid(org.id, q_other.id, "majlis", "Nowhere"),
    }
    r = await call(db, q_majlis.id, "get", "?org_slug=" + org.slug, scopes)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    assert [x["id"] for x in r.json()] == [dallas.id]
    assert r.json()[0] == {"id": dallas.id, "first_name": "F", "last_name": "L", "majlis": "Dallas", "region": "Gulf",
                           "state": "unclaimed"}
    r = await call(db, q_region.id, "get", "?org_slug=" + org.slug, scopes)
    assert sorted(x["id"] for x in r.json()) == sorted([dallas.id, austin.id])
    assert (await call(db, q_other.id, "get", "?org_slug=" + org.slug, scopes)).json() == []
    # an admin sees everyone; the pending member is not "unclaimed"
    r = await call(db, admin_user.id, "get", "?org_slug=" + org.slug)
    assert sorted(x["id"] for x in r.json()) == sorted([dallas.id, austin.id])
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert len(rows) == 1 and rows[0]["id"] == boston.id and rows[0]["state"] == "pending"
    assert rows[0]["claim"]["account_email"] == claimant.email and rows[0]["claim"]["account_name"] == "U 40"
    assert set(rows[0]["claim"]) == {"id", "account_name", "account_email", "created_at", "last_name_matches"}
    # the pending row never reaches a Qaid outside the member's unit
    assert (await call(db, q_majlis.id, "get", f"?org_slug={org.slug}&state=pending", scopes)).json() == []
    assert len((await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=all")).json()) == 3
    # linked rows, optionally for one account (the admin profile dialog)
    dallas.user_id = claimant.id
    await db.commit()
    linked = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=linked&user_id={claimant.id}")).json()
    assert [(x["id"], x["state"]) for x in linked] == [(dallas.id, "linked")]
    assert (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=linked&user_id=99999")).json() == []


async def test_pending_rows_carry_last_name_matches(db, org, admin_user):
    m1 = await mk_member(db, org.id, 1)
    m2 = await mk_member(db, org.id, 2)
    await pending(db, org, m1, await mk_user(db, org.id, 60), reason="last_name_match")
    await pending(db, org, m2, await mk_user(db, org.id, 61), reason="last_name_mismatch")
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert {r["id"]: r["claim"]["last_name_matches"] for r in rows} == {m1.id: True, m2.id: False}


async def test_list_forbidden_for_non_managers(db, org, admin_user, regular_user):
    await mk_member(db, org.id, 1)
    maint = await mk_user(db, org.id, 10, role_id=2)
    dept = await mk_user(db, org.id, 11)
    scopes = {dept.id: qaid(org.id, dept.id, "department", "tabligh")}
    for uid in (maint.id, dept.id, regular_user.id):
        assert (await call(db, uid, "get", "?org_slug=" + org.slug, scopes)).status_code == 403
    assert (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=bogus")).status_code == 422


async def test_approve_links_and_supersedes(db, org, admin_user, regular_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas")
    winner = await mk_user(db, org.id, 50)
    loser = await mk_user(db, org.id, 51)
    c_win = await pending(db, org, m, winner, reason="last_name_match")  # a self-claim only links on approval
    c_lose = await pending(db, org, m, loser)
    q = await mk_user(db, org.id, 52)
    scopes = {q.id: qaid(org.id, q.id)}
    r = await call(db, q.id, "post", f"/claims/{c_win.id}/approve", scopes)
    assert r.status_code == 200, r.text
    await db.refresh(m)
    assert m.user_id == winner.id and m.claim_method == "qaid_approved"
    await db.refresh(c_win)
    await db.refresh(c_lose)
    assert (c_win.status, c_win.decided_by) == ("approved", q.id) and c_win.decided_at is not None
    assert c_lose.status == "superseded"
    assert len(await audits(db, "claim_approved")) == 1
    # a second approval is no longer pending
    assert (await call(db, q.id, "post", f"/claims/{c_win.id}/approve", scopes)).status_code == 409
    assert (await call(db, q.id, "post", f"/claims/{c_lose.id}/approve", scopes)).status_code == 409


async def test_approve_lost_race_marks_superseded_and_409(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder = await mk_user(db, org.id, 53)
    claimant = await mk_user(db, org.id, 54)
    c = await pending(db, org, m, claimant)
    m.user_id = holder.id  # linked behind the queue's back (admin link, import)
    await db.commit()
    r = await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")
    assert r.status_code == 409
    await db.refresh(c)
    await db.refresh(m)
    assert c.status == "superseded" and m.user_id == holder.id


async def test_approve_out_of_scope_403(db, org, admin_user, regular_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf")
    claimant = await mk_user(db, org.id, 60)
    c = await pending(db, org, m, claimant)
    maint = await mk_user(db, org.id, 61, role_id=2)
    dept, other = await mk_user(db, org.id, 62), await mk_user(db, org.id, 63)
    scopes = {dept.id: qaid(org.id, dept.id, "department", "tabligh"), other.id: qaid(org.id, other.id, "majlis", "Austin")}
    for uid in (maint.id, dept.id, other.id, regular_user.id):
        for verb in ("approve", "reject"):
            assert (await call(db, uid, "post", f"/claims/{c.id}/{verb}", scopes)).status_code == 403
    assert (await call(db, admin_user.id, "post", "/claims/9999/approve")).status_code == 403
    await db.refresh(m)
    await db.refresh(c)
    assert m.user_id is None and c.status == "pending"


async def test_reject_marks_rejected(db, org, admin_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas")
    claimant = await mk_user(db, org.id, 70)
    c = await pending(db, org, m, claimant)
    q = await mk_user(db, org.id, 71)
    scopes = {q.id: qaid(org.id, q.id)}
    r = await call(db, q.id, "post", f"/claims/{c.id}/reject", scopes, json={"reason": "not him"})
    assert r.status_code == 200, r.text
    await db.refresh(c)
    await db.refresh(m)
    assert (c.status, c.decided_by) == ("rejected", q.id) and m.user_id is None
    assert [a.reason for a in await audits(db, "claim_rejected")] == ["not him"]
    assert (await call(db, q.id, "post", f"/claims/{c.id}/reject", scopes)).status_code == 409
    # no body at all is fine (reason is optional)
    c2 = await pending(db, org, m, await mk_user(db, org.id, 72))
    assert (await call(db, q.id, "post", f"/claims/{c2.id}/reject", scopes)).status_code == 200
    # a rejected claim stays blocked: the same account cannot re-claim
    assert not await _add_pending(db, org_id=org.id, member_id=m.id, user_id=c.user_id, source="signup_amc", reason="x")


async def test_pending_expire_after_60_days(db, org, admin_user):
    m_old = await mk_member(db, org.id, 1)
    m_new = await mk_member(db, org.id, 2)
    old = await pending(db, org, m_old, await mk_user(db, org.id, 80), age_days=61)
    fresh = await pending(db, org, m_new, await mk_user(db, org.id, 81), age_days=59)
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert [x["claim"]["id"] for x in rows] == [fresh.id]
    await db.refresh(old)
    assert old.status == "expired"
    # the expired member is back in the unclaimed list
    unclaimed = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}")).json()
    assert [x["id"] for x in unclaimed] == [m_old.id]


async def test_approve_expired_claim_409_even_before_a_list_read(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    c = await pending(db, org, m, await mk_user(db, org.id, 82), age_days=61)
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 409
    await db.refresh(c)
    await db.refresh(m)
    assert c.status == "expired" and m.user_id is None


async def test_reclaim_revives_expired_but_not_rejected(db, org):
    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 83)
    c = await pending(db, org, m, u, age_days=61)
    c.status = "expired"
    await db.commit()
    assert await _add_pending(db, org_id=org.id, member_id=m.id, user_id=u.id, source="profile_gate", reason="again")
    await db.commit()
    await db.refresh(c)
    assert c.status == "pending" and c.source == "profile_gate" and c.decided_at is None
    assert c.created_at > utcnow() - timedelta(minutes=1)
    assert len(await audits(db, "claim_pending")) == 2
    c.status = "rejected"
    await db.commit()
    assert not await _add_pending(db, org_id=org.id, member_id=m.id, user_id=u.id, source="signup_amc", reason="x")
    await db.refresh(c)
    assert c.status == "rejected"


async def test_admin_link_unlink(db, org, admin_user, regular_user, other_org):
    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 90)
    mid, uid, org_id, admin_id = m.id, u.id, org.id, admin_user.id  # the shared test session expires objects when a failed link rolls back
    r = await call(db, admin_id, "post", f"/{mid}/link", json={"user_id": uid})
    assert r.status_code == 200, r.text
    await db.refresh(m)
    assert m.user_id == u.id and m.claim_method == "admin"
    # already linked, and the account already holds a row: both 409
    assert (await call(db, admin_id, "post", f"/{mid}/link", json={"user_id": uid})).status_code == 409
    m2 = await mk_member(db, org_id, 2)
    m2id = m2.id
    assert (await call(db, admin_id, "post", f"/{m2id}/link", json={"user_id": uid})).status_code == 409
    # an account outside the member's org is refused
    outsider = await mk_user(db, other_org.id, 91)
    assert (await call(db, admin_id, "post", f"/{m2id}/link", json={"user_id": outsider.id})).status_code == 404
    await db.refresh(m)
    epoch = m.claim_epoch
    r = await call(db, admin_id, "post", f"/{mid}/unlink")
    assert r.status_code == 200, r.text
    await db.refresh(m)
    assert m.user_id is None and m.claim_epoch == epoch + 1
    assert (await call(db, admin_id, "post", f"/{mid}/unlink")).status_code == 409
    assert len(await audits(db, "unlinked")) == 1


async def test_maintainer_cannot_link(db, org, admin_user, regular_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas")
    u = await mk_user(db, org.id, 92)
    maint = await mk_user(db, org.id, 93, role_id=2)
    q = await mk_user(db, org.id, 94)
    scopes = {q.id: qaid(org.id, q.id)}
    for uid in (maint.id, q.id, regular_user.id):
        assert (await call(db, uid, "post", f"/{m.id}/link", scopes, json={"user_id": u.id})).status_code == 403
        assert (await call(db, uid, "post", f"/{m.id}/unlink", scopes)).status_code == 403
    assert (await call(db, admin_user.id, "post", "/9999/link", json={"user_id": u.id})).status_code == 403
    await db.refresh(m)
    assert m.user_id is None


async def test_approve_twice_race_ends_approved_without_superseded(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    claimant = await mk_user(db, org.id, 100)
    c = await pending(db, org, m, claimant)
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 200
    # a second call that slipped past the pending check (race): member already linked to the claimant
    async def skip_check(db_session, claim):
        return None
    with patch("src.routers.mka_members._require_open", side_effect=skip_check):
        r = await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")
    assert r.status_code == 200, r.text
    await db.refresh(c)
    assert c.status == "approved"
    assert await audits(db, "claim_superseded") == []
    assert len(await audits(db, "claim_approved")) == 1  # only the transition that happened
    # and after the second plain call, still 409 from the pending check
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 409


async def test_reject_after_approve_409_and_stays_approved(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    c = await pending(db, org, m, await mk_user(db, org.id, 101))
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 200
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/reject")).status_code == 409
    # the race variant: the pending check is bypassed, the conditional write still refuses
    async def skip_check(db_session, claim):
        return None
    with patch("src.routers.mka_members._require_open", side_effect=skip_check):
        assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/reject")).status_code == 409
    await db.refresh(c)
    assert c.status == "approved"
    assert await audits(db, "claim_rejected") == []


async def test_approve_when_already_linked_to_claimant_approves_not_supersedes(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    claimant = await mk_user(db, org.id, 102)
    c = await pending(db, org, m, claimant)
    m.user_id = claimant.id  # e.g. linked by an import match or admin before the Qaid got to the claim
    await db.commit()
    r = await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")
    assert r.status_code == 200, r.text
    await db.refresh(c)
    assert c.status == "approved" and await audits(db, "claim_superseded") == []


async def test_admin_link_approves_targets_own_pending_claim(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    target, other = await mk_user(db, org.id, 103), await mk_user(db, org.id, 104)
    c_target, c_other = await pending(db, org, m, target), await pending(db, org, m, other)
    assert (await call(db, admin_user.id, "post", f"/{m.id}/link", json={"user_id": target.id})).status_code == 200
    await db.refresh(c_target)
    await db.refresh(c_other)
    assert (c_target.status, c_target.decided_by) == ("approved", admin_user.id)
    assert c_other.status == "superseded"


async def test_admin_link_failure_leaves_the_claim_pending(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder, target = await mk_user(db, org.id, 105), await mk_user(db, org.id, 106)
    c = await pending(db, org, m, target)
    m.user_id = holder.id
    await db.commit()
    assert (await call(db, admin_user.id, "post", f"/{m.id}/link", json={"user_id": target.id})).status_code == 409
    await db.refresh(c)
    assert c.status == "pending" and c.decided_by is None
    assert await audits(db, "claim_approved") == []


async def test_linked_state_and_user_filter_are_admin_only(db, org, admin_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas")
    u = await mk_user(db, org.id, 107)
    m.user_id = u.id
    await db.commit()
    q = await mk_user(db, org.id, 108)
    scopes = {q.id: qaid(org.id, q.id)}
    assert (await call(db, q.id, "get", f"?org_slug={org.slug}&state=linked", scopes)).status_code == 403
    assert (await call(db, q.id, "get", f"?org_slug={org.slug}&user_id={u.id}", scopes)).status_code == 403
    assert (await call(db, q.id, "get", f"?org_slug={org.slug}&state=pending", scopes)).status_code == 200
    assert (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=linked")).status_code == 200


async def test_expiry_on_read_audits_each_claim(db, org, admin_user):
    m1, m2 = await mk_member(db, org.id, 1), await mk_member(db, org.id, 2)
    await pending(db, org, m1, await mk_user(db, org.id, 109), age_days=61)
    await pending(db, org, m2, await mk_user(db, org.id, 110), age_days=70)
    await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")
    await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")  # nothing left to expire
    assert sorted(a.member_id for a in await audits(db, "claim_expired")) == sorted([m1.id, m2.id])


async def test_approve_racing_a_reject_does_not_link(db, org, admin_user):
    from sqlalchemy import update as sa_update
    from src.routers import mka_members as router_mod

    m = await mk_member(db, org.id, 1)
    c = await pending(db, org, m, await mk_user(db, org.id, 111))
    mid, cid, admin_id = m.id, c.id, admin_user.id
    real = router_mod._require_open

    async def open_then_reject(db_session, claim):
        await real(db_session, claim)  # the approve saw it pending ...
        await db_session.execute(sa_update(MkaMemberClaim).where(MkaMemberClaim.id == cid).values(status="rejected"))
        await db_session.commit()  # ... then a reject committed

    with patch("src.routers.mka_members._require_open", side_effect=open_then_reject):
        r = await call(db, admin_id, "post", f"/claims/{cid}/approve")
    assert r.status_code == 409
    await db.refresh(m)
    await db.refresh(c)
    assert m.user_id is None and c.status == "rejected"
    assert await audits(db, "claim_approved") == [] and await audits(db, "claim_superseded") == []


async def test_expiry_audit_not_duplicated_by_a_second_expire(db, org):
    from src.services.mka import member_queue as q

    m = await mk_member(db, org.id, 1)
    await pending(db, org, m, await mk_user(db, org.id, 112), age_days=61)
    org_id = org.id
    assert await q.expire_stale(db, org_id) == 1
    assert await q.expire_stale(db, org_id) == 0
    assert len(await audits(db, "claim_expired")) == 1


async def test_admin_link_with_no_actor_still_approves_targets_claim(db, org):
    # actor None (API-token style system actor): decided_by may stay NULL
    from src.routers.mka_members import _decide

    m = await mk_member(db, org.id, 1)
    c = await pending(db, org, m, await mk_user(db, org.id, 113))
    assert await _decide(db, c.id, "approved", None)
    await db.commit()
    await db.refresh(c)
    assert c.status == "approved" and c.decided_by is None
