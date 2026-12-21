"""MKA fork: the Qaid approval queue, the unclaimed list and the admin link / unlink endpoints (Task 6)."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.user_organizations import UserOrganization
from src.db.organization_config import OrganizationConfig
from src.db.roles import Role, RoleTypeEnum
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.services.mka.member_claim import _add_pending
from src.tests.routers.test_mka_members_import_router import session_client
from src.tests.services.mka.test_member_claim_token import mk_member
from src.tests.services.mka.test_member_claim_token import mk_user as _mk_claim_user


async def mk_user(db, org_id, n, **kw):
    """Accounts here carry the last name ``str(n)``: the queue tests rely on it never matching the roster row's "L"."""
    kw.setdefault("last", str(n))
    return await _mk_claim_user(db, org_id, n, **kw)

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
    assert r.json()[0] == {"id": dallas.id, "first_name": "F", "last_name": "L", "amc_id": None, "email": None,
                           "majlis": "Dallas", "region": "Gulf", "state": "unclaimed"}
    r = await call(db, q_region.id, "get", "?org_slug=" + org.slug, scopes)
    assert sorted(x["id"] for x in r.json()) == sorted([dallas.id, austin.id])
    assert (await call(db, q_other.id, "get", "?org_slug=" + org.slug, scopes)).json() == []
    # an admin sees everyone; the pending member is not "unclaimed"
    r = await call(db, admin_user.id, "get", "?org_slug=" + org.slug)
    assert sorted(x["id"] for x in r.json()) == sorted([dallas.id, austin.id])
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert len(rows) == 1 and rows[0]["id"] == boston.id and rows[0]["state"] == "pending"
    assert rows[0]["claim"]["account_email"] == claimant.email and rows[0]["claim"]["account_name"] == "U 40"
    assert set(rows[0]["claim"]) == {
        "id", "account_name", "account_email", "created_at", "last_name_matches", "reason", "auto_confirms_at"
    }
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
    assert {r["id"]: r["claim"]["last_name_matches"] for r in rows} == {m1.id: False, m2.id: False}  # live: "60" / "61" vs "L"
    assert {r["id"]: r["claim"]["reason"] for r in rows} == {m1.id: "last_name_match", m2.id: "last_name_mismatch"}


async def test_last_name_matches_is_computed_live_not_from_the_reason(db, org, admin_user):
    m = await mk_member(db, org.id, 1)  # last name "L"
    claimant = await mk_user(db, org.id, 62)
    claimant.last_name = "l"  # the same name; the claim was queued for another reason (unverified e-mail)
    await db.commit()
    await pending(db, org, m, claimant, reason="email_unverified")
    (row,) = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert row["claim"]["reason"] == "email_unverified" and row["claim"]["last_name_matches"] is True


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


@pytest.mark.parametrize("verb", ["approve", "reject"])
@pytest.mark.parametrize("change", ["moved_majlis", "purged"])
async def test_a_decision_rechecks_the_qaid_scope_against_the_locked_member(db, org, admin_user, verb, change):
    """A roster import can move (or purge) the member between the scope check and the row lock: the decision must
    then refuse with the same uniform 403 and change nothing."""
    from src.routers import mka_members as R

    m = await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf")
    claimant = await mk_user(db, org.id, 60)
    c = await pending(db, org, m, claimant)
    q = await mk_user(db, org.id, 64)
    scopes = {q.id: qaid(org.id, q.id, "majlis", "Dallas")}
    member_id, claim_id = m.id, c.id
    original = R._claim_in_scope

    async def in_scope_then_import(*args, **kwargs):
        result = await original(*args, **kwargs)  # the Qaid is in scope here...
        row = await db.get(MkaMember, member_id)
        if change == "moved_majlis":
            row.majlis, row.region = "Austin", "Gulf"  # ...and an import then moves the member away
        else:
            await db.delete(row)
        await db.commit()
        return result

    with patch.object(R, "_claim_in_scope", in_scope_then_import):
        r = await call(db, q.id, "post", f"/claims/{claim_id}/{verb}", scopes)
    assert r.status_code == 403 and r.json() == {"detail": "Not allowed"}
    claim = await db.get(MkaMemberClaim, claim_id)
    assert claim is not None and claim.status == "pending"
    if change == "moved_majlis":
        member = await db.get(MkaMember, member_id)
        await db.refresh(member)
        assert member.user_id is None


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
    cid, admin_id = c.id, admin_user.id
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


# --- provisional links (a self-claim links at once; the Qaid confirms or rejects; 30 days auto-confirms) -----------------


async def provisional(db, org, member, user, days_left=30, amc="1001"):
    """A provisionally linked member plus the claimant's pending ``provisional_link`` claim (what a self-claim leaves)."""
    member.user_id, member.link_status, member.amc_id = user.id, "provisional", amc
    member.owner_notice = "sent"  # the ownership email reached the roster address (M2: the clock needs it)
    member.provisional_until = utcnow() + timedelta(days=days_left)
    db.add(MkaUserProfile(user_id=user.id, majlis="Dallas", region="Gulf", amc_id=amc,
                          created_at=str(datetime.now()), updated_at=str(datetime.now())))
    await db.commit()
    return await pending(db, org, member, user, reason="provisional_link")


async def test_approve_provisional_confirms_the_link(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 120)
    c = await provisional(db, org, m, u)
    epoch = m.claim_epoch
    r = await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")
    assert r.status_code == 200, r.text
    await db.refresh(m)
    await db.refresh(c)
    assert (m.user_id, m.link_status, m.provisional_until, m.claim_epoch) == (u.id, "confirmed", None, epoch)
    assert (c.status, c.decided_by) == ("approved", admin_user.id)
    assert [a.user_id for a in await audits(db, "link_confirmed")] == [u.id]
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 409


async def test_reject_provisional_unlinks_and_clears_the_profile_amc(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 121)
    c = await provisional(db, org, m, u, amc="1001")
    uid, epoch = u.id, m.claim_epoch
    r = await call(db, admin_user.id, "post", f"/claims/{c.id}/reject", json={"reason": "not him"})
    assert r.status_code == 200, r.text
    await db.refresh(m)
    await db.refresh(c)
    assert (m.user_id, m.link_status, m.provisional_until, m.claim_method) == (None, None, None, None)
    assert m.claim_epoch == epoch + 1  # outstanding claim links die
    assert c.status == "rejected"
    assert (await db.get(MkaUserProfile, uid)).amc_id is None  # else the next import would relink the account
    assert [a.reason for a in await audits(db, "provisional_rejected")] == ["not him"]
    assert len(await audits(db, "unlinked")) == 1
    # the Qaid said no: the same account cannot claim this member again
    assert not await _add_pending(db, org_id=org.id, member_id=m.id, user_id=uid, source="signup_amc", reason="provisional_link")


async def test_contested_approve_swaps_holder(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder = await mk_user(db, org.id, 122)
    claimant = await mk_user(db, org.id, 123)
    holder_claim = await provisional(db, org, m, holder, amc="1001")
    contested = await pending(db, org, m, claimant, reason="contested_provisional")
    hid, cid_, mid = holder.id, claimant.id, m.id
    r = await call(db, admin_user.id, "post", f"/claims/{contested.id}/approve")
    assert r.status_code == 200, r.text
    await db.refresh(m)
    await db.refresh(contested)
    await db.refresh(holder_claim)
    assert (m.user_id, m.link_status, m.provisional_until, m.claim_method) == (cid_, "confirmed", None, "qaid_approved")
    assert contested.status == "approved" and holder_claim.status == "superseded"
    assert (await db.get(MkaUserProfile, hid)).amc_id is None  # the holder's roster-written AMC is gone ...
    assert (await db.get(MkaUserProfile, cid_)).amc_id == "1001"  # ... and the claimant has it
    assert [a.user_id for a in await audits(db, "unlinked")] == [hid]
    assert sorted(a.user_id for a in await audits(db, "claim_approved")) == [cid_]
    assert [a.user_id for a in await audits(db, "claim_superseded")] == [hid]
    assert sorted(a.user_id for a in await audits(db, "linked")) == [cid_]
    assert (await db.execute(select(MkaMember.id).where(MkaMember.user_id == hid))).first() is None
    assert mid == m.id


async def test_contested_approve_409_when_member_confirmed_meanwhile(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder = await mk_user(db, org.id, 124)
    claimant = await mk_user(db, org.id, 125)
    await provisional(db, org, m, holder)
    contested = await pending(db, org, m, claimant, reason="contested_provisional")
    m.link_status, m.provisional_until = "confirmed", None  # a Qaid / the 30 days got there first
    await db.commit()
    hid = holder.id
    r = await call(db, admin_user.id, "post", f"/claims/{contested.id}/approve")
    assert r.status_code == 409
    await db.refresh(m)
    await db.refresh(contested)
    assert m.user_id == hid and contested.status == "superseded"


async def test_confirming_a_provisional_link_is_refused_while_a_contest_is_pending(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder, other = await mk_user(db, org.id, 126), await mk_user(db, org.id, 127)
    c = await provisional(db, org, m, holder)
    contested = await pending(db, org, m, other, reason="contested_provisional")
    cid, contested_id, mid = c.id, contested.id, m.id
    r = await call(db, admin_user.id, "post", f"/claims/{cid}/approve")
    assert r.status_code == 409 and "decide that claim first" in r.json()["detail"]
    statuses = (await db.execute(select(MkaMemberClaim.status).where(MkaMemberClaim.id.in_([cid, contested_id])))).scalars().all()
    assert statuses == ["pending", "pending"]
    assert (await db.get(MkaMember, mid)).link_status == "provisional"


async def test_confirming_a_provisional_link_needs_the_account_in_the_members_org(db, org, admin_user, other_org):
    m = await mk_member(db, org.id, 1)
    outsider = await mk_user(db, other_org.id, 140)  # signed up before its org join: still provisionally linked
    c = await provisional(db, org, m, outsider)
    cid, mid, outsider_id = c.id, m.id, outsider.id
    r = await call(db, admin_user.id, "post", f"/claims/{cid}/approve")
    assert r.status_code == 409 and "not a member" in r.json()["detail"]
    member = await db.get(MkaMember, mid, populate_existing=True)
    assert (member.user_id, member.link_status) == (outsider_id, "provisional")  # waits; not superseded, not hardened
    assert (await db.get(MkaMemberClaim, cid, populate_existing=True)).status == "pending"


async def test_a_disputed_member_is_marked_and_confirmable_once_the_contest_is_decided(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    holder, other = await mk_user(db, org.id, 126), await mk_user(db, org.id, 127)
    c = await provisional(db, org, m, holder)
    contested = await pending(db, org, m, other, reason="contested_provisional")
    quiet = await mk_member(db, org.id, 2)
    quiet_claim = await provisional(db, org, quiet, await mk_user(db, org.id, 128), amc="1002")
    cid, contested_id, quiet_id = c.id, contested.id, quiet_claim.id
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert {r["claim"]["id"]: r.get("disputed") for r in rows} == {cid: True, contested_id: True, quiet_id: None}
    assert (await call(db, admin_user.id, "post", f"/claims/{contested_id}/reject")).status_code == 200
    assert (await call(db, admin_user.id, "post", f"/claims/{cid}/approve")).status_code == 200


async def test_approve_requires_the_claimant_to_be_in_the_members_org(db, org, admin_user, other_org):
    m = await mk_member(db, org.id, 1)
    outsider = await mk_user(db, other_org.id, 128)
    c = await pending(db, org, m, outsider, reason="last_name_match")
    mid, cid_ = m.id, c.id
    r = await call(db, admin_user.id, "post", f"/claims/{cid_}/approve")
    assert r.status_code == 409
    await db.refresh(c)
    assert c.status == "superseded"
    assert (await db.get(MkaMember, mid)).user_id is None
    assert [a.reason for a in await audits(db, "claim_superseded")] == ["claimant is not a member of the org"]
    assert await audits(db, "linked") == []
    # the same check guards the contested swap
    holder = await mk_user(db, org.id, 129)
    m2 = await mk_member(db, org.id, 2)
    await provisional(db, org, m2, holder, amc="1002")
    out_claim = await pending(db, org, m2, await mk_user(db, other_org.id, 130), reason="contested_provisional")
    assert (await call(db, admin_user.id, "post", f"/claims/{out_claim.id}/approve")).status_code == 409
    assert (await db.get(MkaMember, m2.id)).user_id == holder.id


async def test_pending_rows_show_provisional_links_with_their_auto_confirm_date(db, org, admin_user):
    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 131)
    other = await mk_member(db, org.id, 2)
    await provisional(db, org, m, u, days_left=10)
    await pending(db, org, other, await mk_user(db, org.id, 132), reason="last_name_mismatch")
    rows = {r["id"]: r for r in (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()}
    prov = rows[m.id]["claim"]
    assert prov["reason"] == "provisional_link"
    assert timedelta(days=9) < datetime.fromisoformat(prov["auto_confirms_at"]) - utcnow() <= timedelta(days=10)
    assert rows[other.id]["claim"]["reason"] == "last_name_mismatch" and rows[other.id]["claim"]["auto_confirms_at"] is None


async def test_auto_confirm_after_30_days(db, org, admin_user):
    from src.services.mka import member_queue as q

    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 133)
    c = await provisional(db, org, m, u, days_left=-1)  # provisional_until passed yesterday
    young = await mk_member(db, org.id, 2)
    young_claim = await provisional(db, org, young, await mk_user(db, org.id, 135), days_left=5, amc="1002")
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert [r["claim"]["id"] for r in rows] == [young_claim.id]  # the stale one is no longer waiting
    await db.refresh(m)
    await db.refresh(c)
    await db.refresh(young)
    assert (m.link_status, m.provisional_until, m.user_id) == ("confirmed", None, u.id)
    assert (c.status, c.reason, c.decided_by) == ("approved", "auto_confirmed", None)
    assert young.link_status == "provisional"
    assert await q.confirm_stale_provisional(db, org.id) == 0  # idempotent
    assert [a.member_id for a in await audits(db, "auto_confirmed")] == [m.id]  # exactly one audit


async def test_auto_confirm_never_hardens_the_link_of_a_deactivated_member(db, org, admin_user):
    from src.services.mka import member_queue as q

    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 133)
    c = await provisional(db, org, m, u, days_left=-1)  # past its 30 days...
    m.active = False  # ...but a roster import deactivated the member meanwhile
    await db.commit()
    assert await q.confirm_stale_provisional(db, org.id) == 0
    await db.refresh(m)
    await db.refresh(c)
    assert (m.link_status, m.user_id) == ("provisional", u.id) and c.status == "pending"
    assert await audits(db, "auto_confirmed") == []


async def test_expiry_skips_provisional_link_claims(db, org, admin_user):
    from src.services.mka import member_queue as q

    m = await mk_member(db, org.id, 1)
    u = await mk_user(db, org.id, 136)
    c = await provisional(db, org, m, u, days_left=20)
    c.created_at = utcnow() - timedelta(days=75)  # far past the 60 days that expire every other claim
    await db.commit()
    assert not q.is_expired(c)
    rows = (await call(db, admin_user.id, "get", f"?org_slug={org.slug}&state=pending")).json()
    assert [r["claim"]["id"] for r in rows] == [c.id]
    await db.refresh(c)
    assert c.status == "pending" and await audits(db, "claim_expired") == []
    assert (await call(db, admin_user.id, "post", f"/claims/{c.id}/approve")).status_code == 200  # still decidable


async def test_queue_identity_tiers_exact_keys(db, org, admin_user):
    m = await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf")
    m.amc_id = "1001"
    claimant = await mk_user(db, org.id, 137)
    await db.commit()
    await pending(db, org, m, claimant, reason="last_name_mismatch")
    q_majlis, q_region = await mk_user(db, org.id, 138), await mk_user(db, org.id, 139)
    scopes = {q_majlis.id: qaid(org.id, q_majlis.id, "majlis", "Dallas"), q_region.id: qaid(org.id, q_region.id, "region", "Gulf")}
    path = f"?org_slug={org.slug}&state=pending"
    base = {"id", "majlis", "region", "state", "claim"}
    claim_full = {"id", "account_name", "account_email", "created_at", "last_name_matches", "reason", "auto_confirms_at"}

    (maj,) = (await call(db, q_majlis.id, "get", path, scopes)).json()
    assert set(maj) == base | {"first_name", "last_name", "amc_id", "email"} and set(maj["claim"]) == claim_full
    assert (maj["last_name"], maj["amc_id"], maj["claim"]["account_email"]) == ("L", "1001", claimant.email)

    (reg,) = (await call(db, q_region.id, "get", path, scopes)).json()
    assert set(reg) == base | {"first_name", "last_initial", "amc_id"}
    assert reg["last_initial"] == "L." and "last_name" not in reg
    assert set(reg["claim"]) == claim_full - {"account_email"}
    assert reg["claim"]["account_name"] == "U 1."  # first name + last initial ("137"), never the email
    assert claimant.email not in repr(reg)

    (adm,) = (await call(db, admin_user.id, "get", path)).json()
    assert set(adm) == base | {"first_name", "amc_id"} and set(adm["claim"]) == claim_full  # admins see the claimant in full
    assert "last_name" not in adm and "last_initial" not in adm


def test_national_and_department_tiers_get_first_name_and_amc_only():
    from src.services.mka.member_identity import tier_identity

    m = MkaMember(org_id=1, sf_contact_id="x", first_name="F", last_name="Lname", amc_id="9", majlis="D", region="G",
                  tanzeem="khuddam", sf_status="Active")
    for scope in (Scope("all", 1, "attribute_filter", 1),
                  Scope("filtered", 1, "attribute_filter", 1, filter_field="department", filter_value="tabligh")):
        assert tier_identity(scope, m) == {"first_name": "F", "amc_id": "9"}


# --- deadlocks and lock conflicts (F5) --------------------------------------------------------------------------------


def test_lock_conflicts_are_recognised_by_sqlstate():
    from sqlalchemy.exc import DBAPIError

    from src.routers.mka_members import _is_lock_conflict

    class Orig(Exception):
        def __init__(self, sqlstate):
            self.sqlstate = sqlstate

    assert _is_lock_conflict(DBAPIError("stmt", {}, Orig("40P01"))) is True  # deadlock_detected
    assert _is_lock_conflict(DBAPIError("stmt", {}, Orig("40001"))) is True  # serialization_failure
    assert _is_lock_conflict(DBAPIError("stmt", {}, Orig("23505"))) is False  # unique_violation is a real error


async def test_a_deadlock_during_a_decision_answers_409_not_500(db, org, admin_user):
    from sqlalchemy.exc import DBAPIError

    class Deadlock(Exception):
        sqlstate = "40P01"

    m = await mk_member(db, org.id, 1)
    c = await pending(db, org, m, await mk_user(db, org.id, 140))
    cid, admin_id = c.id, admin_user.id
    with patch("src.routers.mka_members.link_member", side_effect=DBAPIError("stmt", {}, Deadlock())):
        r = await call(db, admin_id, "post", f"/claims/{cid}/approve")
    assert r.status_code == 409 and "try again" in r.json()["detail"]
    assert (await db.get(MkaMemberClaim, cid)).status == "pending"  # nothing was written


import os  # noqa: E402

PG_URL = os.environ.get("MKA_TEST_POSTGRES_URL")


@pytest.mark.skipif(not PG_URL, reason="MKA_TEST_POSTGRES_URL not set")
async def test_concurrent_decisions_on_one_member_never_deadlock_on_postgres():
    """Approve vs approve vs reject on one member: every decision locks the member row first, so they queue up. The
    outcome is one approval and no 500 (a deadlock used to surface as a 500)."""
    import asyncio

    from fastapi import HTTPException, Response
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlmodel import SQLModel

    from src.db.organizations import Organization
    from src.db.users import User
    from src.routers import mka_members as R

    eng = create_async_engine(PG_URL)
    tables = [SQLModel.metadata.tables[t.__tablename__] for t in
              (Organization, Role, User, MkaMember, MkaMemberClaim, MkaMemberAudit, MkaUserProfile, UserOrganization)]
    async with eng.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=tables))
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=tables))
    factory = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    now = str(datetime.now())
    async with factory() as s:
        s.add(Organization(id=1, name="D", slug="d", email="o@e.invalid", org_uuid="o", creation_date=now, update_date=now))
        s.add(Role(id=4, name="User", org_id=1, role_type=RoleTypeEnum.TYPE_ORGANIZATION, role_uuid="role_u", rights={},
                   creation_date=now, update_date=now))
        for i in (1, 2, 3, 9):
            s.add(User(id=i, username=f"u{i}", first_name="A", last_name="Khan", email=f"u{i}@e.invalid", password="x",
                       user_uuid=f"user_{i}", creation_date=now, update_date=now))
        await s.commit()
        for i in (1, 2, 3):
            s.add(UserOrganization(user_id=i, org_id=1, role_id=4, creation_date=now, update_date=now))
        s.add(MkaMember(id=1, org_id=1, sf_contact_id="c1", amc_id="101", first_name="A", last_name="Khan", majlis="Boston",
                        region="Northeast", tanzeem="khuddam", sf_status="active", active=True))
        await s.commit()
        for cid, uid in ((1, 1), (2, 2), (3, 3)):
            s.add(MkaMemberClaim(id=cid, org_id=1, member_id=1, user_id=uid, source="profile_gate", status="pending", reason="last_name_match"))
        await s.commit()

    async def in_scope(claim_id, request, current_user, session):
        claim = await session.get(MkaMemberClaim, claim_id)
        return claim, await session.get(MkaMember, claim.member_id), 9, None

    async def decide(verb, cid):
        async with factory() as session:
            try:
                if verb == "approve":
                    return (await R.api_approve_claim(cid, None, Response(), current_user=None, db_session=session))["status"]
                return (await R.api_reject_claim(cid, None, Response(), None, current_user=None, db_session=session))["status"]
            except HTTPException as exc:
                return exc.status_code

    try:
        with patch.object(R, "_claim_in_scope", in_scope), patch.object(R.claim_token, "scope_manages_member", AsyncMock(return_value=True)):
            results = await asyncio.gather(decide("approve", 1), decide("reject", 1), decide("approve", 2), decide("approve", 3))
        assert all(r in ("approved", "rejected", 409) for r in results), results  # never a deadlock / 500
        async with factory() as session:
            holder = (await session.execute(select(MkaMember.user_id).where(MkaMember.id == 1))).scalars().one()
            approved = (await session.execute(
                select(MkaMemberClaim.id, MkaMemberClaim.user_id).where(MkaMemberClaim.status == "approved")
            )).all()
            # a losing request may answer 409, but the race has exactly one committed winner, and it is the linked holder
            assert len(approved) == 1, approved
            assert approved[0].user_id == holder
    finally:
        await eng.dispose()


async def test_roster_email_in_the_queue_is_majlis_tier_only(db, org, admin_user, regular_user):
    dallas = await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf", email="roster.dallas@example.invalid")
    boston = await mk_member(db, org.id, 3, majlis="Boston", region="Northeast", email="roster.boston@example.invalid")
    await pending(db, org, boston, await mk_user(db, org.id, 40))
    q_majlis, q_region, q_dept, q_national = [await mk_user(db, org.id, n) for n in (41, 42, 43, 44)]
    scopes = {
        q_majlis.id: qaid(org.id, q_majlis.id, "majlis", "Dallas"),
        q_region.id: qaid(org.id, q_region.id, "region", "Gulf"),
    }
    q = "?org_slug=" + org.slug
    # majlis Qaid: unclaimed row carries the roster email
    rows = (await call(db, q_majlis.id, "get", q, scopes)).json()
    assert [(r["id"], r["email"]) for r in rows] == [(dallas.id, "roster.dallas@example.invalid")]
    # the pending state too (Boston Qaid)
    boston_qaid = await mk_user(db, org.id, 45)
    bscopes = {boston_qaid.id: qaid(org.id, boston_qaid.id, "majlis", "Boston")}
    pend = (await call(db, boston_qaid.id, "get", q + "&state=pending", bscopes)).json()
    assert [r["email"] for r in pend] == ["roster.boston@example.invalid"]
    # region, admin and everyone else: no email key on any row, in any state
    for uid, sc in ((q_region.id, scopes), (admin_user.id, None)):
        for state in ("unclaimed", "pending", "all"):
            body = await call(db, uid, "get", f"{q}&state={state}", sc)
            assert body.status_code == 200 and "roster." not in body.text
            assert all("email" not in r for r in body.json())
    # national / department scopes cannot open the queue at all
    for field, value in (("department", "tabligh"),):
        deny = {q_dept.id: qaid(org.id, q_dept.id, field, value)}
        assert (await call(db, q_dept.id, "get", q, deny)).status_code == 403
    assert (await call(db, q_national.id, "get", q, {q_national.id: Scope("all", org.id, "attributes", q_national.id)})).status_code == 403
