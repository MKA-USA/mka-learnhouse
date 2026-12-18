"""MKA fork: roster-email ownership proof and the security-review fixes (E1, E3, I1-I3). Synthetic data only."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.users import User
from src.services.mka import member_queue as queue
from src.services.mka.member_claim import automatch, claim_by_amc
from src.services.mka.member_link import link_member, unlink_member
from src.tests.services.mka.test_member_claim import (  # noqa: F401  (fixtures + helpers shared with the claim tests)
    audit_actions,
    claims,
    fake_rate_limit,
    fresh,
    mk_member,
    mk_user,
    request,
)

SEND = "src.services.mka.member_claim._schedule_ownership_email"
SYNC = "src.services.mka.member_link.sync_member_groups_after_save"


@pytest.fixture(autouse=True)
def _no_side_effects():
    with patch(SYNC, new=AsyncMock()) as sync, patch(SEND, new=MagicMock()) as send:
        sync.send = send
        yield sync


async def claim_of(db, member_id, user_id):
    return (
        await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id))
    ).scalars().first()


# --- E1 -----------------------------------------------------------------------------------------------------


async def test_a_proven_email_equal_to_the_roster_email_links_confirmed(db, org, _no_side_effects):
    u = await mk_user(db, org, 1, email="Same@Test.Invalid ", last="Other")  # last name does not matter for (a)
    m = await mk_member(db, org.id, 1, "1001", email=" same@test.invalid")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status, m.claim_method, m.provisional_until) == (u.id, "confirmed", "signup_amc", None)
    _no_side_effects.send.assert_not_called()  # no ownership email: the account IS the roster email


async def test_a_displaces_a_provisional_holder(db, org, _no_side_effects):
    holder = await mk_user(db, org, 1, last="Khan")
    owner = await mk_user(db, org, 2, last="Khan", email="owner@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")  # (d): provisional
    m.sf_email = "owner@test.invalid"
    db.add(m)
    await db.commit()
    await claim_by_amc(db, request(), owner, "1001", "profile_gate")
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (owner.id, "confirmed")
    held = await claim_of(db, m.id, holder.id)
    assert held.status == "superseded"  # not turned into a rejection by the unlink
    assert "provisional_displaced" in await audit_actions(db)
    assert holder.id in [c.args[1] for c in _no_side_effects.await_args_list]  # the old holder's groups re-sync
    # the displaced account cannot simply take it back: the member is confirmed now
    await claim_by_amc(db, request(), holder, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id == owner.id


async def test_b_different_roster_email_links_provisionally_and_sends_the_ownership_email(db, org, _no_side_effects):
    u = await mk_user(db, org, 1, last="Khan", email="me@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="parent@test.invalid")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (u.id, "provisional")
    _no_side_effects.send.assert_called_once()  # scheduled for AFTER the response (m-4), not sent inline
    assert _no_side_effects.send.call_args.args[2:] == (m.id, u.id)


async def test_c_an_unverified_account_gets_no_link(db, org, _no_side_effects):
    u = await mk_user(db, org, 1, last="Khan", email="me@test.invalid", verified=False)
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="me@test.invalid")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert (c.status, c.reason) == ("pending", "email_unverified")
    # once the inbox is proven, the next attempt re-evaluates the same claim
    u.email_verified = True
    db.add(u)
    await db.commit()
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (u.id, "confirmed")
    assert (await claim_of(db, m.id, u.id)).status == "approved"


async def test_an_unproven_account_cannot_contest(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    stranger = await mk_user(db, org, 2, last="Khan", verified=False)
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")
    await claim_by_amc(db, request(), stranger, "1001", "signup_amc")
    assert {c.user_id for c in await claims(db)} == {holder.id}
    assert (await fresh(db, MkaMember, m.id)).user_id == holder.id


async def test_d_no_roster_email_links_provisionally_without_an_email(db, org, _no_side_effects):
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email=None)
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).link_status == "provisional"
    _no_side_effects.send.assert_not_called()


async def test_e_last_name_mismatch_stays_pending_without_a_link(db, org):
    u = await mk_user(db, org, 1, last="Rana", email="me@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="parent@test.invalid")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert c.reason == "last_name_mismatch"


async def test_a_outside_the_org_does_not_hard_link(db, org):
    from src.db.user_organizations import UserOrganization

    u = await mk_user(db, org, 1, last="Khan", email="me@test.invalid")
    await db.delete((await db.execute(select(UserOrganization).where(UserOrganization.user_id == u.id))).scalars().one())
    await db.commit()
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="me@test.invalid")
    await claim_by_amc(db, request(), u, "1001", "signup_amc", org_id=org.id)  # sign-up: the org join comes later
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (u.id, "provisional")


async def test_a_confirmed_member_is_already_linked(db, org):
    holder = await mk_user(db, org, 1)
    owner = await mk_user(db, org, 2, email="owner@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", email="owner@test.invalid")
    m.user_id, m.link_status = holder.id, "confirmed"
    db.add(m)
    await db.commit()
    await claim_by_amc(db, request(), owner, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id == holder.id


# --- I2: provisional links never wipe other claims; import automatch applies rule (a) ----------------------------------


async def test_a_provisional_link_turns_other_pending_claims_into_contests(db, org):
    rival = await mk_user(db, org, 2, last="Rana")
    me = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), rival, "1001", "signup_amc")  # (e): pending mismatch
    await claim_by_amc(db, request(), me, "1001", "signup_amc")  # provisional link
    assert (await claim_of(db, m.id, rival.id)).reason == "contested_provisional"
    assert (await claim_of(db, m.id, rival.id)).status == "pending"
    assert "claim_contested" in await audit_actions(db)


async def test_automatch_applies_rule_a_to_a_provisional_member(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    owner = await mk_user(db, org, 2, last="Khan", email="owner@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="owner@test.invalid")
    assert await link_member(db, m.id, holder.id, "signup_amc", None, provisional=True)
    counts = await automatch(db, org.id)
    assert counts["displaced_provisional"] == 1
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (owner.id, "confirmed")
    assert "provisional_displaced" in await audit_actions(db)


async def test_automatch_leaves_a_provisional_member_for_an_unverified_email(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    await mk_user(db, org, 2, last="Khan", email="owner@test.invalid", verified=False)
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="owner@test.invalid")
    assert await link_member(db, m.id, holder.id, "signup_amc", None, provisional=True)
    assert (await automatch(db, org.id))["displaced_provisional"] == 0
    assert (await fresh(db, MkaMember, m.id)).user_id == holder.id


# --- I3: an unlink sticks -----------------------------------------------------------------------------------------


async def test_unlink_records_a_rejected_claim_and_blocks_a_self_reclaim(db, org):
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    assert await link_member(db, m.id, u.id, "signup_amc", None, provisional=True)
    await unlink_member(db, m.id, None)
    c = await claim_of(db, m.id, u.id)
    assert c is None or (c.status, c.reason) == ("rejected", "unlinked")
    assert c is not None
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    assert "claim_blocked" in await audit_actions(db)
    # an admin re-link is still allowed
    assert await link_member(db, m.id, u.id, "admin", 99)


async def test_unlink_updates_an_existing_claim_instead_of_inserting(db, org):
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # provisional + a pending provisional_link claim
    await unlink_member(db, m.id, None)
    rows = await claims(db)
    assert [(c.status, c.reason) for c in rows] == [("rejected", "unlinked")]


async def test_a_rejected_account_cannot_contest_either(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    banned = await mk_user(db, org, 2, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=banned.id, source="signup_amc", status="rejected", reason="x"))
    await db.commit()
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")
    await claim_by_amc(db, request(), banned, "1001", "signup_amc")
    assert (await claim_of(db, m.id, banned.id)).status == "rejected"


# --- E3 + I1 -------------------------------------------------------------------------------------------------------


async def stale_provisional(db, org, n=1, sent=True, **kw):
    """A provisional link past its 30 days. ``sent`` = the ownership email reached the roster address (M2: the clock
    only hardens a link whose owner was actually told)."""
    u = await mk_user(db, org, n, last="Khan")
    m = await mk_member(db, org.id, n, f"10{n:02d}", last="Khan", **kw)
    assert await link_member(db, m.id, u.id, "signup_amc", None, provisional=True, owner_notice="sent" if sent else None)
    m = await fresh(db, MkaMember, m.id)
    m.provisional_until = utcnow() - timedelta(days=1)
    db.add(m)
    await db.commit()
    return m, u


async def test_auto_confirm_skips_a_member_with_a_contest(db, org):
    m, _u = await stale_provisional(db, org)
    rival = await mk_user(db, org, 9, last="Khan")
    await claim_by_amc(db, request(), rival, f"10{1:02d}", "signup_amc")
    assert await queue.confirm_stale_provisional(db, org.id) == 0
    m = await fresh(db, MkaMember, m.id)
    assert m.link_status == "provisional"
    assert (await claim_of(db, m.id, rival.id)).status == "pending"  # a contest is never superseded by the clock


async def test_auto_confirm_skips_a_member_with_any_rival_pending_claim(db, org):
    m, _u = await stale_provisional(db, org)
    other = await mk_user(db, org, 9, last="Rana")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=other.id, source="signup_amc", status="pending", reason="last_name_mismatch"))
    await db.commit()
    assert await queue.confirm_stale_provisional(db, org.id) == 0


async def test_auto_confirm_still_confirms_an_undisputed_member(db, org):
    m, _u = await stale_provisional(db, org)
    assert await queue.confirm_stale_provisional(db, org.id) == 1
    assert (await fresh(db, MkaMember, m.id)).link_status == "confirmed"


async def test_a_contest_does_not_expire_while_the_member_is_provisional(db, org):
    m, _u = await stale_provisional(db, org)
    m.provisional_until = utcnow() + timedelta(days=20)
    db.add(m)
    rival = await mk_user(db, org, 9, last="Khan")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=rival.id, source="signup_amc", status="pending",
                          reason="contested_provisional", created_at=utcnow() - timedelta(days=90)))
    await db.commit()
    assert await queue.expire_stale(db, org.id) == 0
    assert (await claim_of(db, m.id, rival.id)).status == "pending"
    # once the member is no longer provisional the stale contest expires like any other claim
    m = await fresh(db, MkaMember, m.id)
    m.link_status = "confirmed"
    db.add(m)
    await db.commit()
    assert await queue.expire_stale(db, org.id) == 1


async def test_overdue_contests_are_escalated(db, org):
    m, _u = await stale_provisional(db, org)
    m.provisional_until = utcnow() + timedelta(days=20)
    db.add(m)
    rival = await mk_user(db, org, 9, last="Khan")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=rival.id, source="signup_amc", status="pending",
                          reason="contested_provisional", created_at=utcnow() - timedelta(days=15)))
    await db.commit()
    assert [x.id for x in await queue.overdue_contest_members(db, org.id)] == [m.id]
    c = await claim_of(db, m.id, rival.id)
    c.created_at = utcnow() - timedelta(days=3)
    await db.commit()
    assert await queue.overdue_contest_members(db, org.id) == []


# --- M4: read paths survive a lock conflict; digest wording ------------------------------------------------------------


async def test_read_path_auto_confirm_skips_on_a_lock_conflict(db, org):
    from sqlalchemy.exc import DBAPIError

    org_id = org.id

    class Deadlock(Exception):
        pgcode = "40P01"

    with patch.object(queue, "confirm_stale_provisional", side_effect=DBAPIError("stmt", {}, Deadlock())):
        assert await queue.confirm_stale_provisional_safely(db, org_id) == 0

    class Other(Exception):
        pgcode = "23505"

    with patch.object(queue, "confirm_stale_provisional", side_effect=DBAPIError("stmt", {}, Other())):
        with pytest.raises(DBAPIError):
            await queue.confirm_stale_provisional_safely(db, org_id)


def test_digest_line_calls_out_disputes_and_flags():
    from src.services.mka import automation_templates as tpl

    mail = tpl.render_digest(
        addressee="Qaid, Dallas", cycle_label="2026-27", scope_label="Dallas", counts={}, needs_nudge=[],
        url="https://ilm.example/dash", claims_waiting=3, claims_url="https://ilm.example/members", claims_only=True,
        claims_overdue=2, claims_flagged=1,
    )
    assert "3 membership claims waiting for you (2 disputed for over 14 days; 1 flagged as not theirs by the email owner)" in mail.text
    only_flags = tpl.render_digest(
        addressee="Qaid, Dallas", cycle_label="2026-27", scope_label="Dallas", counts={}, needs_nudge=[],
        url="https://ilm.example/dash", claims_waiting=0, claims_url="https://ilm.example/members", claims_only=True,
        claims_flagged=1,
    )
    assert "Membership claims: 1 flagged as not theirs by the email owner" in only_flags.text


# --- round 2 ---------------------------------------------------------------------------------------------------------


async def test_a_shared_roster_email_is_not_proof_of_which_member(db, org, _no_side_effects):
    u = await mk_user(db, org, 1, last="Khan", email="family@test.invalid")
    m1 = await mk_member(db, org.id, 1, "1001", last="Khan", email="family@test.invalid")
    m2 = await mk_member(db, org.id, 2, "1002", last="Khan", email="FAMILY@test.invalid ")
    m1_id, m2_id, uid = m1.id, m2.id, u.id
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    m1 = await fresh(db, MkaMember, m1_id)
    # not a confirmed link by email: the provisional path (last name) takes it, and nobody is displaced
    assert (m1.user_id, m1.link_status) == (uid, "provisional")
    assert (await fresh(db, MkaMember, m2_id)).user_id is None
    _no_side_effects.send.assert_not_called()  # the account email equals the roster email: nothing to prove by mail


async def test_a_shared_roster_email_never_displaces_a_provisional_holder(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    owner = await mk_user(db, org, 2, last="Khan", email="family@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await mk_member(db, org.id, 2, "1002", last="Rana", email="family@test.invalid")
    m_id, holder_id, owner_id = m.id, holder.id, owner.id
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")  # (d) provisional
    m = await fresh(db, MkaMember, m_id)
    m.sf_email = "family@test.invalid"  # now shared by two active members
    db.add(m)
    await db.commit()
    await claim_by_amc(db, request(), owner, "1001", "profile_gate")
    m = await fresh(db, MkaMember, m_id)
    assert m.user_id == holder_id and m.link_status == "provisional"
    assert (await claim_of(db, m_id, owner_id)).reason == "contested_provisional"


async def test_automatch_skips_a_shared_roster_email(db, org):
    await mk_user(db, org, 1, last="Khan", email="family@test.invalid")
    m1 = await mk_member(db, org.id, 1, "1001", last="Khan", email="family@test.invalid")
    await mk_member(db, org.id, 2, "1002", last="Khan", email="family@test.invalid")
    m1_id = m1.id
    await automatch(db, org.id)
    assert (await fresh(db, MkaMember, m1_id)).user_id is None


async def test_an_unverified_claim_filed_before_the_link_does_not_block_auto_confirm(db, org):
    squatter = await mk_user(db, org, 9, last="Khan", verified=False)
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    mid, sid = m.id, squatter.id
    await claim_by_amc(db, request(), squatter, "1001", "signup_amc")  # pending email_unverified
    u = await mk_user(db, org, 2, last="Khan")
    assert await link_member(db, mid, u.id, "signup_amc", None, provisional=True, owner_notice="sent")
    row = await claim_of(db, mid, sid)
    assert (row.status, row.reason) == ("pending", "email_unverified")  # NOT turned into a contest
    assert await queue.has_contest(db, mid) is False
    m = await fresh(db, MkaMember, mid)
    m.provisional_until = utcnow() - timedelta(days=1)
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, org.id) == 1
    assert (await fresh(db, MkaMember, mid)).link_status == "confirmed"


async def test_rule_a_overrides_only_an_owner_rejection(db, org):
    u = await mk_user(db, org, 1, last="Khan", email="own1@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="own1@test.invalid")
    mid, uid, oid = m.id, u.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=uid, source="signup_amc", status="rejected", reason="owner_rejected"))
    await db.commit()
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    m = await fresh(db, MkaMember, mid)
    assert (m.user_id, m.link_status) == (uid, "confirmed")
    assert (await claim_of(db, mid, uid)).status == "approved"


@pytest.mark.parametrize("reason", ["unlinked", "qaid said no", None])
async def test_qaid_rejections_and_admin_unlinks_are_hard_blocks_for_rule_a_and_automatch(db, org, reason):
    u = await mk_user(db, org, 1, last="Khan", email="own1@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="own1@test.invalid")
    mid, uid, oid = m.id, u.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=uid, source="signup_amc", status="rejected", reason=reason))
    await db.commit()
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # self-claim, rule (a)
    assert (await fresh(db, MkaMember, mid)).user_id is None
    await automatch(db, oid)  # import email match
    assert (await fresh(db, MkaMember, mid)).user_id is None
    assert (await claim_of(db, mid, uid)).status == "rejected"


async def test_automatch_does_not_displace_a_provisional_holder_for_a_hard_blocked_account(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    owner = await mk_user(db, org, 2, last="Khan", email="own@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    mid, hid, oid, ownid = m.id, holder.id, org.id, owner.id
    await link_member(db, mid, hid, "signup_amc", None, provisional=True)
    m = await fresh(db, MkaMember, mid)
    m.sf_email = "own@test.invalid"
    db.add(m)
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=ownid, source="signup_amc", status="rejected", reason="unlinked"))
    await db.commit()
    await automatch(db, oid)
    assert (await fresh(db, MkaMember, mid)).user_id == hid


async def test_an_admin_unlink_overwrites_an_owner_rejected_row_but_an_actorless_one_does_not(db, org):
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    mid, uid, oid = m.id, u.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=uid, source="signup_amc", status="rejected", reason="owner_rejected"))
    await db.commit()
    assert await link_member(db, mid, uid, "admin", 99)
    await unlink_member(db, mid, actor_user_id=None)
    assert (await claim_of(db, mid, uid)).reason == "owner_rejected"  # actor-less: history kept
    assert await link_member(db, mid, uid, "admin", 99)
    await unlink_member(db, mid, actor_user_id=99)
    row = await claim_of(db, mid, uid)
    assert (row.status, row.reason, row.decided_by) == ("rejected", "unlinked", 99)


async def test_a_case_b_link_never_auto_confirms_without_an_ownership_email_sent_audit(db, org):
    u = await mk_user(db, org, 1, last="Khan", email="me@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="parent@test.invalid")
    mid, oid = m.id, org.id
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # provisional; the send is mocked: nothing was sent
    m = await fresh(db, MkaMember, mid)
    m.provisional_until = utcnow() - timedelta(days=1)
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, oid) == 0
    assert (await fresh(db, MkaMember, mid)).link_status == "provisional"
    m = await fresh(db, MkaMember, mid)
    m.owner_notice = "sent"
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, oid) == 1


async def test_a_shared_email_proof_does_not_override_a_block(db, org):
    u = await mk_user(db, org, 1, last="Khan", email="family@test.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="family@test.invalid")
    await mk_member(db, org.id, 2, "1002", last="Khan", email="family@test.invalid")
    mid, uid, oid = m.id, u.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=uid, source="signup_amc", status="rejected", reason="owner_rejected"))
    await db.commit()
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, mid)).user_id is None


async def test_auto_confirm_leaves_an_account_outside_the_org_provisional_and_audits_it(db, org):
    from sqlalchemy import text

    m, u = await stale_provisional(db, org)
    mid, uid, oid = m.id, u.id, org.id
    await db.execute(text("DELETE FROM userorganization WHERE user_id = :u"), {"u": uid})
    await db.commit()
    assert await queue.confirm_stale_provisional(db, oid) == 0
    assert await queue.confirm_stale_provisional(db, oid) == 0  # twice: still one audit row
    assert (await fresh(db, MkaMember, mid)).link_status == "provisional"
    skipped = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "auto_confirm_skipped"))).scalars().all()
    assert len(skipped) == 1


# --- round 4: owner_notice -------------------------------------------------------------------------------------------


async def case_b(db, org, n=1):
    u = await mk_user(db, org, n, last="Khan", email=f"me{n}@test.invalid")
    m = await mk_member(db, org.id, n, f"10{n:02d}", last="Khan", email=f"parent{n}@test.invalid")
    mid, uid, oid = m.id, u.id, org.id
    await claim_by_amc(db, request(), u, f"10{n:02d}", "profile_gate")
    return mid, uid, oid, u


async def make_stale(db, mid):
    m = await fresh(db, MkaMember, mid)
    m.provisional_until = utcnow() - timedelta(days=1)
    db.add(m)
    await db.commit()


async def test_a_case_b_link_is_owner_notice_required_and_stays_so_after_a_crash(db, org):
    mid, uid, oid, _u = await case_b(db, org)
    assert (await fresh(db, MkaMember, mid)).owner_notice == "required"  # the send was only scheduled (mocked): crash
    await make_stale(db, mid)
    assert await queue.confirm_stale_provisional(db, oid) == 0
    assert (await fresh(db, MkaMember, mid)).link_status == "provisional"


async def test_a_case_d_link_has_no_owner_notice(db, org):
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    mid = m.id
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, mid)).owner_notice is None


async def test_changing_the_account_email_does_not_release_the_gate(db, org):
    mid, uid, oid, u = await case_b(db, org)
    user = await db.get(User, uid)
    user.email = "parent1@test.invalid"  # now equals the roster email
    db.add(user)
    await db.commit()
    await make_stale(db, mid)
    assert await queue.confirm_stale_provisional(db, oid) == 0


async def test_a_sent_notice_from_an_earlier_link_does_not_satisfy_a_new_link(db, org):
    mid, uid, oid, u = await case_b(db, org)
    m = await fresh(db, MkaMember, mid)
    m.owner_notice = "sent"
    db.add(m)
    await db.commit()
    await unlink_member(db, mid, actor_user_id=99)
    assert (await fresh(db, MkaMember, mid)).owner_notice is None  # unlink clears it
    u2 = await mk_user(db, org, 2, last="Khan", email="me2@test.invalid")
    await claim_by_amc(db, request(), u2, "1001", "profile_gate")
    m = await fresh(db, MkaMember, mid)
    assert (m.user_id, m.owner_notice) == (u2.id, "required")
    await make_stale(db, mid)
    assert await queue.confirm_stale_provisional(db, oid) == 0


async def test_delivery_sets_sent_only_for_the_current_link_and_releases_the_gate(db, org):
    from src.services.mka import member_ownership as own

    mid, uid, oid, _u = await case_b(db, org)

    class Box:
        def __call__(self, **kw):
            pass

    with patch("src.services.mka.member_ownership.email_pipeline.deliver_message", side_effect=Box()), patch(
        "src.services.mka.member_ownership.get_org_signup_base_url", new=AsyncMock(return_value="https://t.invalid")
    ), patch.dict("os.environ", {"MKA_MEMBER_CLAIM_SECRET": "test-secret-not-real"}):
        assert await own.send_ownership_email(db, request(), mid, uid) is True
    m = await fresh(db, MkaMember, mid)
    assert m.owner_notice == "sent"
    assert "ownership_email_sent" in await audit_actions(db)
    m.provisional_until = utcnow() - timedelta(days=1)
    db.add(m)
    from src.db.mka_member import MkaMemberOwnershipToken

    for t in (await db.execute(select(MkaMemberOwnershipToken))).scalars().all():
        t.expires_at = utcnow() - timedelta(minutes=1)
        db.add(t)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, oid) == 1
    assert (await fresh(db, MkaMember, mid)).owner_notice is None  # cleared on confirm


async def test_the_queue_row_flags_owner_not_notified(db, org):
    mid, uid, oid, _u = await case_b(db, org)
    rows = await _pending_rows(db, org)
    assert [r for r in rows if r["id"] == mid][0].get("owner_not_notified") is True
    m = await fresh(db, MkaMember, mid)
    m.owner_notice = "sent"
    db.add(m)
    await db.commit()
    assert "owner_not_notified" not in [r for r in await _pending_rows(db, org) if r["id"] == mid][0]


async def _pending_rows(db, org):
    from src.services.mka.compliance_scope import Scope

    return await queue.list_members(db, Scope("all", org.id, "superadmin", 1), "pending")


async def test_the_ownership_token_parser_refuses_out_of_range_integers(monkeypatch):
    import base64
    import json

    from src.services.mka import member_ownership as own

    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    secret = own._secret()

    def forge(**over):
        p = {"a": "confirm", "j": "x", "m": 1, "u": 1, "e": 0, "x": 2_000_000_000, **over}
        sig = own._sign(secret, p["a"], p["j"], p["m"], p["u"], p["e"], p["x"]) if max(p["m"], p["u"]) < 2**63 else b"\0"
        enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
        return f"{enc(json.dumps(p).encode())}.{enc(sig)}"

    assert own._parse(forge()) is not None
    for bad in ({"m": 2**63}, {"u": 2**64}, {"m": 0}, {"u": -1}, {"e": -1}, {"x": 10**30}):
        assert own._parse(forge(**bad)) is None, bad


async def test_auto_confirm_needs_an_ownership_email_that_was_actually_sent(db, org):
    """M2: 30-day auto-confirm stays, but only for a link whose owner email was sent to the roster address. No roster
    email at all (rule d), a notice still 'required', or a test-redirected mail: the link waits for the Qaid."""
    unsent, _u = await stale_provisional(db, org, 1, sent=False)  # rule (d): there is no roster address to tell
    required, _v = await stale_provisional(db, org, 2, sent=False)
    required = await fresh(db, MkaMember, required.id)
    required.owner_notice = "required"  # an email was due but never left
    db.add(required)
    sent, _w = await stale_provisional(db, org, 3, sent=True)
    await db.commit()
    unsent_id, required_id, sent_id = unsent.id, required.id, sent.id
    assert await queue.confirm_stale_provisional(db, org.id) == 1
    assert (await fresh(db, MkaMember, unsent_id)).link_status == "provisional"
    assert (await fresh(db, MkaMember, required_id)).link_status == "provisional"
    assert (await fresh(db, MkaMember, sent_id)).link_status == "confirmed"
