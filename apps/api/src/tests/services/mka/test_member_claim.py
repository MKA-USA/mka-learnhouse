"""MKA fork: AMC claim at sign-up / profile gate and import auto-match (synthetic data only)."""

from datetime import datetime
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from starlette.requests import Request

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.routers import mka_profile as r
from src.services.mka.member_claim import automatch, claim_by_amc
from src.services.users.mka_profile import MkaProfileIn

PATCH_RL = "src.services.mka.member_claim.check_rate_limit"


@pytest.fixture(autouse=True)
def fake_rate_limit():
    counts: dict[str, int] = {}

    def fake(key, max_attempts, window_seconds, r=None):
        n = counts.get(key, 0) + 1
        if counts.get(key, 0) >= max_attempts:
            return False, counts[key], window_seconds
        counts[key] = n
        return True, n, window_seconds

    with patch(PATCH_RL, side_effect=fake) as m:
        m.counts = counts
        yield m


def request(host="8.8.8.8") -> Request:
    return Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b"", "client": (host, 1)})


async def mk_user(db, org, n: int, last="Khan", email=None, verified=True) -> User:
    u = User(
        username=f"mc{n}", first_name="U", last_name=last, email=email or f"mc{n}@test.invalid",
        password="x", user_uuid=f"user_mc{n}", email_verified=verified, creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    db.add(UserOrganization(user_id=u.id, org_id=org.id, role_id=4,
                            creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return u


async def mk_member(db, org_id: int, n: int, amc: str | None, last="Khan", email=None, active=True) -> MkaMember:
    m = MkaMember(
        org_id=org_id, sf_contact_id=f"003{n:015d}", amc_id=amc, first_name="F", last_name=last, sf_email=email,
        majlis="Dallas", region="Gulf", tanzeem="khuddam", sf_status="Active", active=active,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def fresh(db, model, id_):
    return (await db.execute(select(model).where(model.id == id_).execution_options(populate_existing=True))).scalars().one()


async def claims(db):
    return (await db.execute(select(MkaMemberClaim))).scalars().all()


async def audit_actions(db):
    return [a.action for a in (await db.execute(select(MkaMemberAudit).order_by(MkaMemberAudit.id))).scalars().all()]


async def test_self_claim_match_links_provisionally(db, org):
    u = await mk_user(db, org, 1)
    m = await mk_member(db, org.id, 1, "1001")
    with patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()) as sync:
        await claim_by_amc(db, request(), u, "1001", "profile_gate")
    sync.assert_not_awaited()  # M2: nothing roster-derived (groups, enrolments) before the link is confirmed
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.claim_method, m.link_status) == (u.id, "signup_amc", "provisional")
    assert timedelta(days=29, hours=23) < m.provisional_until - utcnow() <= timedelta(days=30)
    (c,) = await claims(db)  # the Qaid's confirm item
    assert (c.member_id, c.user_id, c.status, c.source, c.reason) == (m.id, u.id, "pending", "profile_gate", "provisional_link")
    assert await audit_actions(db) == ["claim_pending", "linked"]


async def test_self_claim_outcome_identical_for_match_and_mismatch(db, org):
    match = await mk_user(db, org, 1, last="Khan")
    mismatch = await mk_user(db, org, 2, last="Rana")
    m1 = await mk_member(db, org.id, 1, "1001", last="Khan")
    m2 = await mk_member(db, org.id, 2, "1002", last="Khan")
    assert await claim_by_amc(db, request(), match, "1001", "signup_amc") is None
    assert await claim_by_amc(db, request(), mismatch, "1002", "signup_amc") is None
    assert (await fresh(db, MkaMember, m1.id)).user_id == match.id  # provisional
    assert (await fresh(db, MkaMember, m2.id)).user_id is None  # mismatch: no link
    by_member = {c.member_id: c for c in await claims(db)}
    assert (by_member[m1.id].status, by_member[m1.id].reason) == ("pending", "provisional_link")
    assert (by_member[m2.id].status, by_member[m2.id].reason) == ("pending", "last_name_mismatch")
    assert by_member[m1.id].source == by_member[m2.id].source == "signup_amc"


async def test_contested_provisional_creates_pending_no_link(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    other = await mk_user(db, org, 2, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")
    await claim_by_amc(db, request(), other, "1001", "signup_amc")
    m = await fresh(db, MkaMember, m.id)
    assert (m.user_id, m.link_status) == (holder.id, "provisional")  # the first claimant keeps the link
    by_user = {c.user_id: c for c in await claims(db)}
    assert by_user[holder.id].reason == "provisional_link" and by_user[holder.id].status == "pending"
    assert (by_user[other.id].reason, by_user[other.id].status) == ("contested_provisional", "pending")


async def test_a_verified_retry_turns_an_unverified_claim_into_a_recorded_contest(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    rival = await mk_user(db, org, 2, last="Rana", verified=False)
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), rival, "1001", "signup_amc")  # unlinked member, unverified inbox: pending only
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")  # then somebody else is linked provisionally
    assert [c.reason for c in await claims(db) if c.user_id == rival.id] == ["email_unverified"]
    rival.email_verified = True
    await db.commit()
    await claim_by_amc(db, request(), rival, "1001", "signup_amc")  # verified now: the same claim is a contest
    assert [c.reason for c in await claims(db) if c.user_id == rival.id] == ["contested_provisional"]
    contested = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "claim_contested"))).scalars().all()
    assert [(a.member_id, a.user_id) for a in contested] == [(m.id, rival.id)]


async def test_provisional_holder_is_contested_whatever_the_last_name(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    stranger = await mk_user(db, org, 2, last="Rana")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), holder, "1001", "signup_amc")
    await claim_by_amc(db, request(), stranger, "1001", "signup_amc")
    by_user = {c.user_id: c for c in await claims(db)}
    assert (by_user[stranger.id].status, by_user[stranger.id].reason) == ("pending", "contested_provisional")
    assert (await fresh(db, MkaMember, m.id)).user_id == holder.id  # the Qaid judges; no link meanwhile


async def test_confirmed_link_is_already_linked_even_for_matching_name(db, org):
    holder = await mk_user(db, org, 1, last="Khan")
    other = await mk_user(db, org, 2, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    m.user_id, m.link_status = holder.id, "confirmed"
    db.add(m)
    await db.commit()
    await claim_by_amc(db, request(), other, "1001", "signup_amc")
    assert await claims(db) == []
    assert "already_linked" in await audit_actions(db)


async def test_rejected_claim_blocks_a_new_provisional_link(db, org):
    u = await mk_user(db, org, 1)
    m = await mk_member(db, org.id, 1, "1001")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=u.id, source="signup_amc", status="rejected", reason="provisional_link"))
    await db.commit()
    await claim_by_amc(db, request(), u, "1001", "signup_amc")
    assert (await fresh(db, MkaMember, m.id)).user_id is None  # the Qaid already said no
    assert [c.status for c in await claims(db)] == ["rejected"]


async def test_repeat_self_claim_does_not_duplicate(db, org):
    u = await mk_user(db, org, 1)
    await mk_member(db, org.id, 1, "1001")
    await claim_by_amc(db, request(), u, "1001", "signup_amc")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # now holds a row: already_linked
    assert len(await claims(db)) == 1


async def test_claim_name_mismatch_creates_pending(db, org):
    u = await mk_user(db, org, 1, last="Rana")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert (c.member_id, c.user_id, c.status, c.source, c.reason) == (m.id, u.id, "pending", "profile_gate", "last_name_mismatch")
    assert "claim_pending" in await audit_actions(db)


async def test_a_partial_last_name_does_not_link(db, org):
    """M2: "Khan" must not claim "Ali Khan" (no suffix rule); an exact name still does, diacritics aside."""
    u = await mk_user(db, org, 1, last="Khan")
    m = await mk_member(db, org.id, 1, "1001", last="Ali Khan")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert (c.status, c.reason) == ("pending", "last_name_mismatch")
    exact = await mk_user(db, org, 2, last="ALI  khan")
    m2 = await mk_member(db, org.id, 2, "1002", last="Ali Khan")
    await claim_by_amc(db, request(), exact, "1002", "profile_gate")
    assert (await fresh(db, MkaMember, m2.id)).user_id == exact.id


async def test_claim_already_linked_creates_no_link_and_is_silent(db, org):
    owner = await mk_user(db, org, 1)
    thief = await mk_user(db, org, 2)
    m = await mk_member(db, org.id, 1, "1001")
    m.user_id = owner.id  # linked through a roster path (a self-claim never links)
    db.add(m)
    await db.commit()
    await claim_by_amc(db, request(), thief, "1001", "profile_gate")  # does not raise
    assert (await fresh(db, MkaMember, m.id)).user_id == owner.id
    assert await claims(db) == []
    assert "already_linked" in await audit_actions(db)


async def test_claim_unknown_amc_silent(db, org):
    u = await mk_user(db, org, 1)
    await mk_member(db, org.id, 1, "1001")
    await claim_by_amc(db, request(), u, "9999", "profile_gate")
    assert await claims(db) == []
    assert await audit_actions(db) == ["unknown_amc"]


async def test_claim_other_org_member_is_unknown(db, org, other_org):
    u = await mk_user(db, org, 1)
    m = await mk_member(db, other_org.id, 1, "1001")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    assert await claims(db) == []


async def test_claim_repeat_does_not_duplicate_pending(db, org):
    u = await mk_user(db, org, 1, last="Rana")
    await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert len(await claims(db)) == 1


async def test_claim_rate_limited_after_5(db, org, fake_rate_limit):
    u = await mk_user(db, org, 1)
    m = await mk_member(db, org.id, 1, "1001")
    for _ in range(5):
        await claim_by_amc(db, request(), u, "9999", "profile_gate")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # 6th: silent, no link
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    assert (await audit_actions(db))[-1] == "rate_limited"
    assert any(k.startswith("mka_claim:user:") for k in fake_rate_limit.counts)
    assert "mka_claim:ip:8.8.8.8" in fake_rate_limit.counts


async def test_claim_ip_limit_200_per_hour(db, org):
    users = [await mk_user(db, org, i) for i in range(1, 203)]
    m = await mk_member(db, org.id, 1, "1001")
    for u in users[:200]:
        await claim_by_amc(db, request("8.8.4.4"), u, "9999", "profile_gate")
    await claim_by_amc(db, request("8.8.4.4"), users[200], "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    assert (await audit_actions(db))[-1] == "rate_limited"


async def put_me(db, user, amc):
    return await r.api_put_me(
        body=MkaProfileIn(majlis="Dallas", amc_id=amc), request=request(), current_user=user, db_session=db
    )


async def test_profile_put_returns_neutral_claim(db, org, fake_rate_limit):
    await mk_member(db, org.id, 1, "1001")                      # match target
    await mk_member(db, org.id, 2, "1002")                      # mismatch target
    await mk_member(db, org.id, 3, "1003", active=False)        # inactive
    taken = await mk_member(db, org.id, 4, "1004")              # already claimed
    owner = await mk_user(db, org, 90)
    taken.user_id = owner.id
    db.add(taken)
    await db.commit()
    match = await mk_user(db, org, 1)
    match_id = match.id
    mismatch = await mk_user(db, org, 2, last="Rana")
    unknown = await mk_user(db, org, 3)
    inactive = await mk_user(db, org, 4)
    claimed = await mk_user(db, org, 5)
    limited = await mk_user(db, org, 6)
    non_linking = {
        "mismatch": await put_me(db, mismatch, "1002"),
        "unknown": await put_me(db, unknown, "7777"),
        "inactive": await put_me(db, inactive, "1003"),
        "claimed": await put_me(db, claimed, "1004"),
    }
    working_limiter = fake_rate_limit.side_effect  # the fixture's counting fake: restore it, never None (fails closed)
    fake_rate_limit.side_effect = lambda *a, **k: (False, 99, 60)
    non_linking["limited"] = await put_me(db, limited, "1001")
    fake_rate_limit.side_effect = working_limiter
    expected = {"complete": True, "majlis": "Dallas", "region": "Gulf", "mobile": None, "amc_id": None,
                "tanzeem": None, "claim": "submitted"}  # M2: the account's own profile for every outcome
    for name, out in non_linking.items():
        assert out == expected, name
    contested_user = await mk_user(db, org, 7)
    linked = await put_me(db, match, "1001")  # a matching self-claim links provisionally: same response
    contested = await put_me(db, contested_user, "1001")  # provisionally held by somebody else: same response
    # the FULL response is identical whatever the outcome: a link must not leak through amc_id / majlis / region / tanzeem
    for out in (linked, contested):
        assert out == expected
    held = (await db.execute(select(MkaMember.user_id).where(MkaMember.amc_id == "1001"))).scalar_one()
    assert held == match_id  # the linked case DID link (the response just does not show it)
    again = await r.api_put_me(body=MkaProfileIn(majlis="Dallas"), request=request(), current_user=match, db_session=db)
    assert "claim" not in again and "claim_status" not in again


async def test_google_signup_claims_via_profile_put(db, org):
    u = await mk_user(db, org, 1)  # Google sign-up: account exists, no profile
    m = await mk_member(db, org.id, 1, "1001")
    assert (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == u.id))).first() is None
    out = await put_me(db, u, "1001")
    assert out["claim"] == "submitted"
    assert (await fresh(db, MkaMember, m.id)).user_id == u.id  # provisionally linked, the Qaid confirms
    (c,) = await claims(db)
    assert (c.member_id, c.user_id, c.status, c.reason) == (m.id, u.id, "pending", "provisional_link")


async def _signup_user(db) -> User:
    u = User(username="su", first_name="S", last_name="Khan", email="su@test.invalid", password="x", email_verified=True,
             user_uuid="user_su", creation_date=str(datetime.now()), update_date=str(datetime.now()))
    db.add(u)
    await db.commit()
    await db.refresh(u)
    return u


async def test_signup_hook_with_explicit_org_links_provisionally(db, org, other_org):
    from src.services.users.mka_profile import save_signup_profile

    u = await _signup_user(db)  # no org membership yet; roster rows exist in two orgs
    m = await mk_member(db, org.id, 1, "1001")
    other = await mk_member(db, other_org.id, 2, "1001")
    await save_signup_profile(db, u, MkaProfileIn(majlis="Dallas", amc_id="1001"), org_id=org.id, request=request())
    assert (await fresh(db, MkaMember, m.id)).user_id == u.id and (await fresh(db, MkaMember, other.id)).user_id is None
    (c,) = await claims(db)  # one pending claim, in the org being joined only
    assert (c.org_id, c.member_id, c.source, c.reason) == (org.id, m.id, "signup_amc", "provisional_link")


async def test_signup_hook_without_org_never_claims(db, org):
    from src.services.users.mka_profile import save_signup_profile

    u = await _signup_user(db)
    m = await mk_member(db, org.id, 1, "1001")
    await save_signup_profile(db, u, MkaProfileIn(majlis="Dallas", amc_id="1001"))  # create_user_without_org
    assert (await fresh(db, MkaMember, m.id)).user_id is None and await claims(db) == []


async def test_no_membership_and_multiple_roster_orgs_is_claim_no_org(db, org, other_org):
    u = await _signup_user(db)
    a = await mk_member(db, org.id, 1, "1001")
    b = await mk_member(db, other_org.id, 2, "1001")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")  # no org passed, no membership
    assert (await fresh(db, MkaMember, a.id)).user_id is None and (await fresh(db, MkaMember, b.id)).user_id is None
    assert await claims(db) == []
    assert await audit_actions(db) == []  # no org to audit under


async def test_no_membership_single_roster_org_is_still_claim_no_org(db, org):
    u = await _signup_user(db)
    m = await mk_member(db, org.id, 1, "1001")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None


async def test_claim_audits_record_the_masked_submitted_amc(db, org):
    u = await mk_user(db, org, 1, last="Rana")
    await mk_member(db, org.id, 1, "1001", last="Khan")
    await claim_by_amc(db, request(), u, "9999", "profile_gate")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    reasons = [a.reason for a in (await db.execute(select(MkaMemberAudit))).scalars().all()]
    assert reasons and all("amc=***" in (x or "") for x in reasons)  # masked: 4 characters or fewer leave just ***
    assert not any("9999" in (x or "") or "1001" in (x or "") for x in reasons)


async def test_limiter_unavailable_fails_closed(db, org, fake_rate_limit):
    u = await mk_user(db, org, 1)
    m = await mk_member(db, org.id, 1, "1001")
    fake_rate_limit.side_effect = RuntimeError("redis down")
    await claim_by_amc(db, request(), u, "1001", "profile_gate")
    assert (await fresh(db, MkaMember, m.id)).user_id is None and await claims(db) == []
    (a,) = (await db.execute(select(MkaMemberAudit))).scalars().all()
    assert a.action == "rate_limit_unavailable" and "amc=***" in a.reason and "1001" not in a.reason


# --- automatch -----------------------------------------------------------------------------------------------


async def set_profile_amc(db, user, amc):
    db.add(MkaUserProfile(user_id=user.id, majlis="Dallas", region="Gulf", amc_id=amc,
                          created_at=str(datetime.now()), updated_at=str(datetime.now())))
    await db.commit()


async def test_automatch_by_amc_requires_name(db, org):
    good = await mk_user(db, org, 1, last="Khan")
    bad = await mk_user(db, org, 2, last="Rana")
    await set_profile_amc(db, good, "1001")
    await set_profile_amc(db, bad, "1002")
    m1 = await mk_member(db, org.id, 1, "1001", last="Khan")
    m2 = await mk_member(db, org.id, 2, "1002", last="Khan")
    counts = await automatch(db, org.id)
    assert counts == {"linked_by_amc": 1, "linked_by_email": 0, "pending": 1, "skipped_shared_email": 0, "displaced_provisional": 0, "skipped_office_account": 0}
    assert (await fresh(db, MkaMember, m1.id)).claim_method == "import_match"
    assert (await fresh(db, MkaMember, m2.id)).user_id is None
    (c,) = await claims(db)
    assert (c.member_id, c.user_id, c.source) == (m2.id, bad.id, "import_match")
    assert (await automatch(db, org.id))["pending"] == 0  # idempotent: no duplicate claim
    assert len(await claims(db)) == 1


async def test_an_import_match_approves_the_accounts_own_pending_claim(db, org):
    """The account already has a pending claim on the member the import now links it to: it must not linger undecided
    on a confirmed member, where the queue and digest never show it."""
    from src.services.mka.member_claim import _add_pending

    u = await mk_user(db, org, 1, last="Khan")
    await set_profile_amc(db, u, "1001")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    assert await _add_pending(db, org_id=org.id, member_id=m.id, user_id=u.id, source="signup_amc", reason="email_unverified")
    await db.commit()
    assert (await automatch(db, org.id))["linked_by_amc"] == 1
    (c,) = await claims(db)
    await db.refresh(c)
    assert (c.status, c.reason, c.decided_by) == ("approved", "import_match", None)
    assert (await fresh(db, MkaMember, m.id)).user_id == u.id
    assert "claim_approved" in await audit_actions(db)


async def test_automatch_by_unique_email(db, org):
    u = await mk_user(db, org, 1, last="Different", email="Person@Example.invalid")
    m = await mk_member(db, org.id, 1, "1001", last="Khan", email="person@example.invalid")
    counts = await automatch(db, org.id)
    assert counts["linked_by_email"] == 1
    assert (await fresh(db, MkaMember, m.id)).user_id == u.id


async def test_automatch_unverified_email_goes_pending(db, org):
    u = await mk_user(db, org, 1, email="p@example.invalid", verified=False)
    m = await mk_member(db, org.id, 1, "1001", email="p@example.invalid")
    counts = await automatch(db, org.id)
    assert counts["linked_by_email"] == 0 and counts["pending"] == 1
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert (c.member_id, c.user_id, c.source, c.reason) == (m.id, u.id, "import_match", "email_unverified")


async def test_automatch_verified_but_inbox_unproven_goes_pending(db, org):
    u = await mk_user(db, org, 1, email="p@example.invalid", verified=True)
    u.email_verified_at = ""  # self-hosted signup marked verified, inbox never proven
    db.add(u)
    await db.commit()
    m = await mk_member(db, org.id, 1, "1001", email="p@example.invalid")
    counts = await automatch(db, org.id)
    assert counts["linked_by_email"] == 0 and counts["pending"] == 1
    assert (await fresh(db, MkaMember, m.id)).user_id is None
    (c,) = await claims(db)
    assert (c.user_id, c.reason) == (u.id, "email_unverified")


async def test_automatch_by_amc_ignores_email_verification(db, org):
    u = await mk_user(db, org, 1, last="Khan", verified=False)
    await set_profile_amc(db, u, "1001")
    m = await mk_member(db, org.id, 1, "1001", last="Khan")
    assert (await automatch(db, org.id))["linked_by_amc"] == 1
    assert (await fresh(db, MkaMember, m.id)).user_id == u.id


async def test_automatch_shared_email_skipped(db, org):
    await mk_user(db, org, 1, email="family@example.invalid")
    a = await mk_member(db, org.id, 1, "1001", email="family@example.invalid")
    b = await mk_member(db, org.id, 2, "1002", email="Family@example.invalid")
    counts = await automatch(db, org.id)
    assert counts["skipped_shared_email"] == 2 and counts["linked_by_email"] == 0
    assert (await fresh(db, MkaMember, a.id)).user_id is None and (await fresh(db, MkaMember, b.id)).user_id is None


async def test_automatch_conflicting_amc_goes_pending(db, org):
    u = await mk_user(db, org, 1, email="x@example.invalid")
    await set_profile_amc(db, u, "2002")  # belongs to another roster member (Z)
    z = await mk_member(db, org.id, 2, "2002", last="Zed", email=None)
    y = await mk_member(db, org.id, 1, "1001", last="Khan", email="x@example.invalid")
    counts = await automatch(db, org.id)
    assert counts["linked_by_email"] == 0 and counts["linked_by_amc"] == 0
    assert (await fresh(db, MkaMember, y.id)).user_id is None
    pend = {(c.member_id, c.user_id, c.reason) for c in await claims(db)}
    assert (y.id, u.id, "amc_conflict") in pend
    assert (z.id, u.id, "last_name_mismatch") in pend  # rule 1: AMC held, last name differs


async def test_automatch_skips_accounts_already_linked(db, org):
    u = await mk_user(db, org, 1, email="x@example.invalid")
    first = await mk_member(db, org.id, 1, "1001")
    first.user_id = u.id
    db.add(first)
    await db.commit()
    await mk_member(db, org.id, 2, "1002", email="x@example.invalid")
    assert await automatch(db, org.id) == {"linked_by_amc": 0, "linked_by_email": 0, "pending": 0, "skipped_shared_email": 0, "displaced_provisional": 0, "skipped_office_account": 0}


async def test_run_import_apply_fills_automatch(db, org):
    from src.tests.services.mka.test_members_import import do_import, row

    u = await mk_user(db, org, 1, email="m1@example.invalid")
    report = await do_import(db, org, [row(1)], apply=True)
    assert report.automatch["linked_by_email"] == 1
    m = (await db.execute(select(MkaMember))).scalars().one()
    assert m.user_id == u.id
    dry = await do_import(db, org, [row(1)], apply=False)
    assert dry.automatch is None


async def test_run_import_automatch_failure_does_not_fail_import(db, org):
    from src.tests.services.mka.test_members_import import do_import, row

    with patch("src.services.mka.member_claim.automatch", side_effect=RuntimeError("boom")):
        report = await do_import(db, org, [row(1)], apply=True)
    assert report.automatch == {"error": "RuntimeError"} and report.created == 1
    assert len((await db.execute(select(MkaMember))).scalars().all()) == 1


async def test_self_claim_on_a_shared_roster_inbox_sends_no_ownership_email(db, org):
    """CodeRabbit (PR 82): a family inbox shared by several members must not get an ownership email, whatever the
    claimant's own address is; only the Qaid confirms."""
    u = await mk_user(db, org, 61, email="personal61@test.invalid")
    m = await mk_member(db, org.id, 61, "6101", email="family61@test.invalid")
    await mk_member(db, org.id, 62, "6102", email="Family61@test.invalid")
    with patch("src.services.mka.member_claim._schedule_ownership_email") as scheduled, \
            patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        await claim_by_amc(db, request(), u, "6101", "profile_gate")
    scheduled.assert_not_called()
    m = await fresh(db, MkaMember, m.id)
    assert (m.link_status, m.owner_notice) == ("provisional", None)


async def test_self_claim_on_an_unshared_roster_inbox_still_sends_the_ownership_email(db, org):
    u = await mk_user(db, org, 63, email="personal63@test.invalid")
    m = await mk_member(db, org.id, 63, "6301", email="owner63@test.invalid")
    with patch("src.services.mka.member_claim._schedule_ownership_email") as scheduled, \
            patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        await claim_by_amc(db, request(), u, "6301", "profile_gate")
    scheduled.assert_called_once()
    assert (await fresh(db, MkaMember, m.id)).owner_notice == "required"
