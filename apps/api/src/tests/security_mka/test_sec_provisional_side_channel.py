"""M2 side channel: a provisional link must leave the SAME state as a miss everywhere the account can see.

A hit (matching last name, roster email differs: provisional) and a miss (wrong last name: pending) must not differ in
the account's profile, its synced groups or anything derived from them. Roster values land only once the link is
confirmed (Qaid, ownership email or the 30-day auto-confirm). Synthetic data only."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.services.mka import member_queue as queue
from src.services.mka.member_claim import claim_by_amc
from src.services.mka.member_link import apply_member_to_profile
from src.tests.services.mka.test_member_claim import fresh, mk_member, mk_user, request

SYNC = "src.services.mka.member_link.sync_member_groups_after_save"
SEND = "src.services.mka.member_claim._schedule_ownership_email"
STATE = ("majlis", "region", "tanzeem", "amc_id", "mobile")


@pytest.fixture(autouse=True)
def _sync():
    with patch(SYNC, new=AsyncMock()) as sync, patch(SEND, new=MagicMock()):
        yield sync


async def profile_of(db, uid):
    row = (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == uid).execution_options(populate_existing=True))).scalars().first()
    return None if row is None else {k: getattr(row, k) for k in STATE}


async def seed_profile(db, uid):
    now = str(datetime.now())
    db.add(MkaUserProfile(user_id=uid, majlis="Albany", region="Northeast", tanzeem="khadim", mobile="5550100", created_at=now, updated_at=now))
    await db.commit()


async def hit_and_miss(db, org):
    """Same stored profile for both; the roster row says majlis Dallas / khuddam / AMC 1001."""
    hit = await mk_user(db, org, 1, last="Khan", email="me@test.invalid")
    miss = await mk_user(db, org, 2, last="Rana", email="me2@test.invalid")
    hit_id, miss_id = hit.id, miss.id
    m1 = await mk_member(db, org.id, 1, "1001", last="Khan", email="parent@test.invalid")
    m2 = await mk_member(db, org.id, 2, "1002", last="Khan", email="parent2@test.invalid")
    m1id, m2id, oid = m1.id, m2.id, org.id
    for uid in (hit_id, miss_id):
        await seed_profile(db, uid)
    await claim_by_amc(db, request(), hit, "1001", "profile_gate")
    await claim_by_amc(db, request("8.8.4.4"), miss, "1002", "profile_gate")
    return hit_id, miss_id, m1id, m2id, oid


async def test_a_provisional_hit_leaves_profile_and_groups_identical_to_a_miss(db, org, _sync):
    hit_id, miss_id, m1id, m2id, _oid = await hit_and_miss(db, org)
    assert (await fresh(db, MkaMember, m1id)).link_status == "provisional"  # it really was a hit
    assert (await fresh(db, MkaMember, m2id)).user_id is None  # and the other really was a miss
    assert await profile_of(db, hit_id) == await profile_of(db, miss_id)
    assert await profile_of(db, hit_id) == {"majlis": "Albany", "region": "Northeast", "tanzeem": "khadim", "amc_id": None, "mobile": "5550100"}
    _sync.assert_not_awaited()  # no group (and so no course enrolment) sync for either


async def test_a_provisional_claim_does_not_move_another_accounts_amc(db, org, _sync):
    holder = await mk_user(db, org, 5, last="Other")
    hid = holder.id
    now = str(datetime.now())
    db.add(MkaUserProfile(user_id=hid, majlis="Albany", region="Northeast", tanzeem="khadim", amc_id="1001", created_at=now, updated_at=now))
    await db.commit()
    claimant = await mk_user(db, org, 6, last="Khan", email="me@test.invalid")
    await mk_member(db, org.id, 6, "1001", last="Khan", email="parent@test.invalid")
    await claim_by_amc(db, request(), claimant, "1001", "profile_gate")
    assert (await profile_of(db, hid))["amc_id"] == "1001"  # the roster does not win before the link is confirmed


async def test_the_import_does_not_push_roster_values_onto_a_provisional_profile(db, org, _sync):
    hit_id, _miss, m1id, _m2, _oid = await hit_and_miss(db, org)
    member = await fresh(db, MkaMember, m1id)
    await apply_member_to_profile(db, member, hit_id)
    assert (await profile_of(db, hit_id))["majlis"] == "Albany"


async def test_auto_confirm_applies_the_roster_values_and_syncs(db, org, _sync):
    hit_id, _miss, m1id, _m2, oid = await hit_and_miss(db, org)
    m = await fresh(db, MkaMember, m1id)
    m.provisional_until, m.owner_notice = utcnow() - timedelta(days=1), "sent"
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, oid) == 1
    assert await profile_of(db, hit_id) == {"majlis": "Dallas", "region": "Gulf", "tanzeem": "khadim", "amc_id": "1001", "mobile": "5550100"}
    _sync.assert_awaited_once()


async def test_a_qaid_confirm_applies_the_roster_values_and_syncs(db, org, _sync):
    hit_id, _miss, m1id, _m2, oid = await hit_and_miss(db, org)
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == m1id, MkaMemberClaim.user_id == hit_id))).scalars().one()
    assert await queue.confirm_provisional(db, claim_id=claim.id, member_id=m1id, org_id=oid, claimant=hit_id, actor=99)
    assert (await profile_of(db, hit_id))["amc_id"] == "1001"
    assert (await profile_of(db, hit_id))["majlis"] == "Dallas"
    _sync.assert_awaited_once()


async def test_an_ownership_email_confirm_applies_the_roster_values_and_syncs(db, org, _sync, monkeypatch):
    from src.services.mka import member_ownership as ownership

    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    hit_id, _miss, m1id, _m2, _oid = await hit_and_miss(db, org)
    member = await fresh(db, MkaMember, m1id)
    token, row = ownership._mint(b"test-secret-not-real", member, hit_id, "confirm", utcnow())
    db.add(row)
    await db.commit()
    assert await ownership.redeem(db, token, "confirm") == "confirmed"
    assert (await profile_of(db, hit_id))["amc_id"] == "1001"
    _sync.assert_awaited_once()
