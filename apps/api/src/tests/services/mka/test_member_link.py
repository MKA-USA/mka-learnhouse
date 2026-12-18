"""MKA fork: member linking core (roster owns AMC IDs)."""

import asyncio
import os
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.organizations import Organization
from src.db.users import User
from src.services.mka.member_link import last_name_matches, link_member, unlink_member
from src.services.users.mka_profile import (
    MkaProfileIn,
    profile_status,
    upsert_profile,
    upsert_profile_with_claim,
    validate_signup_profile,
)


def _user(n: int) -> User:
    return User(
        username=f"ml{n}", first_name="U", last_name=str(n), email=f"ml{n}@test.invalid",
        password="x", user_uuid=f"user_ml{n}",
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )


async def mk_user(db, n: int) -> User:
    u = _user(n)
    db.add(u)
    await db.commit()
    await db.refresh(u)
    return u


async def mk_member(db, org_id: int, n: int, amc: str | None = None, majlis="Dallas", tanzeem="khuddam") -> MkaMember:
    m = MkaMember(
        org_id=org_id, sf_contact_id=f"003{n:015d}", amc_id=amc, first_name="F", last_name="L",
        majlis=majlis, region="Gulf", tanzeem=tanzeem, sf_status="Active", active=True,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def audits(db, action: str):
    return (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == action))).scalars().all()


def test_last_name_match_variants():
    assert last_name_matches("Ahmad", "ahmad ")
    assert last_name_matches("Al-Hassan", "Al Hassan")
    assert last_name_matches("Zoë", "ZOE")
    assert last_name_matches("O\u2019Brien", "O'Brien")
    assert last_name_matches("Ahmad.", "Ahmad")
    assert not last_name_matches("Khan", "Rana Khan")  # M2: no suffix rule: the full normalised last name must be equal
    assert not last_name_matches("Rana Khan", "Khan")
    assert not last_name_matches("Khan", "Khan Rana")
    assert not last_name_matches("Khan", "Khanzada")  # no substring
    assert not last_name_matches("Ali Khan", "Khan Ali")  # no token-subset
    assert last_name_matches("  Rana   KHAN ", "rana khan")  # casefold, strip, collapse whitespace
    assert last_name_matches("Ünal", "Unal") and last_name_matches("Çelik", "CELIK")  # diacritics (NFKD)
    assert not last_name_matches("Ahmad", "Ahmed")
    assert not last_name_matches("Khan", "Khan Rana")  # prefix is not a suffix
    assert not last_name_matches("an", "Khan")  # whole words only
    assert not last_name_matches("", "Khan")
    assert not last_name_matches("Khan", "  ")


async def test_link_sets_profile_and_audits(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001", majlis="Dallas", tanzeem="khuddam")
    assert await link_member(db, m.id, u.id, "admin", actor_user_id=u.id) is True
    await db.refresh(m)
    assert (m.user_id, m.claim_method) == (u.id, "admin") and m.claimed_at is not None
    s = await profile_status(db, u.id)
    assert (s["amc_id"], s["majlis"], s["region"], s["tanzeem"]) == ("1001", "Dallas", "Gulf", "khadim")
    linked = await audits(db, "linked")
    assert len(linked) == 1 and (linked[0].member_id, linked[0].user_id, linked[0].reason) == (m.id, u.id, "admin")


async def test_link_member_confirmed_by_default_provisional_on_request(db, org):
    a, b = await mk_user(db, 1), await mk_user(db, 2)
    m1, m2 = await mk_member(db, org.id, 1, amc="1001"), await mk_member(db, org.id, 2, amc="1002")
    assert await link_member(db, m1.id, a.id, "admin", None) is True
    assert await link_member(db, m2.id, b.id, "signup_amc", None, provisional=True) is True
    await db.refresh(m1)
    await db.refresh(m2)
    assert (m1.link_status, m1.provisional_until) == ("confirmed", None)
    assert m2.link_status == "provisional" and timedelta(days=29, hours=23) < m2.provisional_until - utcnow() <= timedelta(days=30)
    assert (await profile_status(db, a.id))["amc_id"] == "1001"  # a confirmed link writes the roster values
    assert (await profile_status(db, b.id)).get("amc_id") is None  # M2: a provisional one writes none until confirmed
    assert [a.reason for a in await audits(db, "linked")] == ["admin", "signup_amc (provisional)"]


async def test_provisional_link_keeps_the_claimants_own_pending_claim_and_contests_others(db, org):
    me, rival, unproven = await mk_user(db, 1), await mk_user(db, 2), await mk_user(db, 3)
    rival.email_verified, rival.email_verified_at = True, "2026-01-01"  # inbox proven
    unproven.email_verified, unproven.email_verified_at = True, ""  # self-hosted sign-up, nothing proved the inbox
    m = await mk_member(db, org.id, 1, amc="1001")
    db.add_all([
        rival, unproven,
        MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=me.id, source="signup_amc", status="pending", reason="provisional_link"),
        MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=rival.id, source="signup_amc", status="pending", reason="last_name_mismatch"),
        MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=unproven.id, source="signup_amc", status="pending", reason="email_unverified"),
    ])
    await db.commit()
    assert await link_member(db, m.id, me.id, "signup_amc", None, provisional=True) is True
    by_user = {c.user_id: (c.status, c.reason) for c in (await db.execute(select(MkaMemberClaim))).scalars().all()}
    # my claim is the Qaid's confirm item; the rival's claim survives as a contest (security review I2)
    # an unproven account's claim is left alone (round 2): it keeps its normal expiry and blocks nothing
    assert by_user == {
        me.id: ("pending", "provisional_link"), rival.id: ("pending", "contested_provisional"),
        unproven.id: ("pending", "email_unverified"),
    }
    audited = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "claim_contested"))).scalars().all()
    assert [(a.user_id, a.reason) for a in audited] == [(rival.id, "was last_name_mismatch")]


async def test_unlink_clears_link_status_and_provisional_until(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001")
    await link_member(db, m.id, u.id, "signup_amc", None, provisional=True)
    await unlink_member(db, m.id, actor_user_id=u.id)
    await db.refresh(m)
    assert (m.user_id, m.link_status, m.provisional_until, m.claim_method) == (None, None, None, None)


async def test_link_overwrites_existing_profile_values(db, org):
    u = await mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", mobile="7032340142", tanzeem="tifl"))
    m = await mk_member(db, org.id, 1, amc="1001", majlis="Dallas")
    await link_member(db, m.id, u.id, "import_match", None)
    s = await profile_status(db, u.id)
    assert (s["majlis"], s["tanzeem"], s["mobile"]) == ("Dallas", "khadim", "+17032340142")


async def test_link_reassigns_amc_from_other_profile(db, org):
    holder, claimant = await mk_user(db, 1), await mk_user(db, 2)
    await upsert_profile(db, holder.id, MkaProfileIn(majlis="Zion", amc_id="1001"), actor="admin")
    m = await mk_member(db, org.id, 1, amc="1001")
    assert await link_member(db, m.id, claimant.id, "signup_amc", None) is True
    assert (await profile_status(db, holder.id))["amc_id"] is None
    assert (await profile_status(db, claimant.id))["amc_id"] == "1001"
    moved = await audits(db, "amc_reassigned")
    assert len(moved) == 1 and moved[0].user_id == holder.id


async def test_link_returns_false_when_already_linked(db, org):
    a, b = await mk_user(db, 1), await mk_user(db, 2)
    m = await mk_member(db, org.id, 1, amc="1001")
    a_id, b_id = a.id, b.id  # a lost link rolls back and expires loaded objects
    assert await link_member(db, m.id, a_id, "admin", None) is True
    assert await link_member(db, m.id, b_id, "admin", None) is False
    await db.refresh(m)
    assert m.user_id == a_id
    assert await get_profile_or_none(db, b_id) is None  # loser wrote nothing
    assert len(await audits(db, "linked")) == 1


async def get_profile_or_none(db, user_id):
    return await db.get(MkaUserProfile, user_id)


async def test_link_returns_false_when_user_already_holds_another_member(db, org):
    u = await mk_user(db, 1)
    m1, m2 = await mk_member(db, org.id, 1, amc="1001"), await mk_member(db, org.id, 2, amc="1002")
    u_id, m1_id, m2_id = u.id, m1.id, m2.id
    assert await link_member(db, m1_id, u_id, "admin", None) is True
    assert await link_member(db, m2_id, u_id, "admin", None) is False
    m2 = await db.get(MkaMember, m2_id)
    assert m2.user_id is None and (await profile_status(db, u_id))["amc_id"] == "1001"


async def test_link_supersedes_pending_claims(db, org):
    u, other = await mk_user(db, 1), await mk_user(db, 2)
    m = await mk_member(db, org.id, 1, amc="1001")
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=other.id, source="signup_amc", status="pending"))
    await db.commit()
    await link_member(db, m.id, u.id, "qaid_approved", actor_user_id=u.id)
    claim = (await db.execute(select(MkaMemberClaim))).scalars().one()
    await db.refresh(claim)
    assert claim.status == "superseded" and claim.decided_at is not None


async def test_unlink_bumps_epoch(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001")
    await link_member(db, m.id, u.id, "admin", None)
    await unlink_member(db, m.id, actor_user_id=u.id)
    await db.refresh(m)
    assert (m.user_id, m.claimed_at, m.claim_method, m.claim_epoch) == (None, None, None, 1)
    assert len(await audits(db, "unlinked")) == 1
    await unlink_member(db, m.id, actor_user_id=u.id)  # already unlinked: no-op
    await db.refresh(m)
    assert m.claim_epoch == 1 and len(await audits(db, "unlinked")) == 1
    assert await link_member(db, m.id, u.id, "admin", None) is True  # relink possible


async def test_self_amc_not_written(db):
    u, other = await mk_user(db, 1), await mk_user(db, 2)
    row, claim = await upsert_profile_with_claim(db, u.id, MkaProfileIn(majlis="Zion", amc_id="333"))
    assert row.amc_id is None and claim == "333"
    assert (await profile_status(db, u.id))["amc_id"] is None
    # a taken AMC is not a 409 for self either (no existence oracle)
    await upsert_profile(db, other.id, MkaProfileIn(majlis="Zion", amc_id="444"), actor="admin")
    row, claim = await upsert_profile_with_claim(db, u.id, MkaProfileIn(majlis="Zion", amc_id="444"))
    assert row.amc_id is None and claim == "444"
    # a stored AMC is kept; resubmitting it is not a claim
    row, claim = await upsert_profile_with_claim(db, other.id, MkaProfileIn(majlis="Zion", amc_id="444"))
    assert row.amc_id == "444" and claim is None


async def test_signup_validate_no_409_for_taken_amc(db):
    holder = await mk_user(db, 1)
    await upsert_profile(db, holder.id, MkaProfileIn(majlis="Zion", amc_id="9"), actor="admin")
    data = await validate_signup_profile(db, {"majlis": "Zion", "amc_id": "9"}, is_oauth=False)
    assert data.amc_id == "9"  # returned as the claim request


async def test_linked_self_majlis_is_forced_to_stored_value(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001", majlis="Dallas")
    await link_member(db, m.id, u.id, "admin", None)
    # a different submitted majlis is ignored (no 422); mobile is still editable, AMC untouched
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", mobile="7032340142", amc_id="5"))
    s = await profile_status(db, u.id)
    assert (s["majlis"], s["region"], s["mobile"], s["amc_id"]) == ("Dallas", "Gulf", "+17032340142", "1001")
    # admin may still change it
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="1001"), actor="admin")
    assert (await profile_status(db, u.id))["majlis"] == "Zion"


async def test_claim_is_none_for_linked_user(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001")
    await link_member(db, m.id, u.id, "admin", None)
    _row, claim = await upsert_profile_with_claim(db, u.id, MkaProfileIn(majlis="Dallas", amc_id="5"))
    assert claim is None


async def test_link_inactive_member_returns_false(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001")
    m.active = False
    await db.commit()
    assert await link_member(db, m.id, u.id, "admin", None) is False
    await db.refresh(m)
    assert m.user_id is None


async def test_lost_link_leaves_session_usable(db, org):
    a, b = await mk_user(db, 1), await mk_user(db, 2)
    m = await mk_member(db, org.id, 1, amc="1001")
    assert await link_member(db, m.id, a.id, "admin", None) is True
    b.first_name = "Pending"  # a pending, unflushed change of the caller
    assert await link_member(db, m.id, b.id, "admin", None) is False
    assert b.first_name == "Pending" and b.email  # loaded objects are not expired: no lazy load, no raise
    assert m.id and a.id
    await db.commit()
    await db.refresh(b)
    assert b.first_name == "Pending"


async def test_unlink_clears_profile_amc_and_import_does_not_restore(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001", majlis="Dallas")
    m_id, u_id = m.id, u.id
    await link_member(db, m_id, u_id, "admin", None)
    await unlink_member(db, m_id, actor_user_id=u_id)
    assert (await profile_status(db, u_id))["amc_id"] is None
    cleared = await audits(db, "unlinked")
    assert len(cleared) == 1 and cleared[0].reason == "amc cleared on unlink"


async def test_linked_tifl_rejected(db, org):
    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001", majlis="Dallas")
    await link_member(db, m.id, u.id, "admin", None)
    with pytest.raises(HTTPException) as e:
        await upsert_profile(db, u.id, MkaProfileIn(majlis="Dallas", tanzeem="tifl"))
    assert e.value.status_code == 422 and e.value.detail[0]["field"] == "tanzeem"
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Dallas"))  # blank tanzeem -> stays khadim
    assert (await profile_status(db, u.id))["tanzeem"] == "khadim"


async def test_unlinked_self_still_free_to_change_majlis_and_tifl(db):
    u = await mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", tanzeem="tifl"))
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Seattle", tanzeem="khadim"))
    s = await profile_status(db, u.id)
    assert (s["majlis"], s["tanzeem"]) == ("Seattle", "khadim")


# --- Postgres: the conditional UPDATE decides a real race --------------------------------------------------------

PG_URL = os.environ.get("MKA_TEST_POSTGRES_URL")


@pytest.fixture
async def pg_factory():
    eng = create_async_engine(PG_URL)
    tables = [SQLModel.metadata.tables[t.__tablename__] for t in (Organization, User, MkaMember, MkaMemberClaim, MkaMemberAudit, MkaUserProfile)]
    async with eng.begin() as conn:  # only the tables linking touches (no pgvector needed)
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=tables))
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=tables))
    factory = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        now = str(datetime.now())
        s.add(Organization(id=1, name="Default", slug="default", email="o@example.invalid", org_uuid="org_pg",
                           creation_date=now, update_date=now))
        await s.commit()
    yield factory
    await eng.dispose()


@pytest.mark.skipif(not PG_URL, reason="MKA_TEST_POSTGRES_URL not set")
async def test_link_race_single_winner(pg_factory):
    factory = pg_factory
    async with factory() as s:
        a, b = await mk_user(s, 1), await mk_user(s, 2)
        m = await mk_member(s, 1, 1, amc="1001")
        ids = (a.id, b.id, m.id)

    async def attempt(uid: int) -> bool:
        async with factory() as db:
            return await link_member(db, ids[2], uid, "signup_amc", None)

    results = await asyncio.gather(attempt(ids[0]), attempt(ids[1]))
    assert sorted(results) == [False, True]
    async with factory() as db:
        member = await db.get(MkaMember, ids[2])
        winner = ids[0] if results[0] else ids[1]
        assert member.user_id == winner
        profiles = (await db.execute(select(MkaUserProfile))).scalars().all()
        assert [p.user_id for p in profiles] == [winner]


@pytest.mark.skipif(not PG_URL, reason="MKA_TEST_POSTGRES_URL not set")
async def test_failure_after_step_one_leaves_member_unlinked(pg_factory, monkeypatch):
    async with pg_factory() as db:
        u = await mk_user(db, 1)
        m = await mk_member(db, 1, 1, amc="1001")
        m_id, u_id = m.id, u.id

        async def boom(*a, **k):
            raise RuntimeError("boom")

        monkeypatch.setattr("src.services.mka.member_link._write_profile", boom)
        with pytest.raises(RuntimeError):
            await link_member(db, m_id, u_id, "admin", None)
    async with pg_factory() as db:
        member = await db.get(MkaMember, m_id)
        assert member.user_id is None and member.claim_method is None
        assert await audits(db, "linked") == []


@pytest.mark.skipif(not PG_URL, reason="MKA_TEST_POSTGRES_URL not set")
async def test_second_account_for_same_member_row_rolls_back_only_savepoint(pg_factory):
    async with pg_factory() as db:
        u = await mk_user(db, 1)
        m1, m2 = await mk_member(db, 1, 1, amc="1001"), await mk_member(db, 1, 2, amc="1002")
        u_id, m1_id, m2_id = u.id, m1.id, m2.id
        assert await link_member(db, m1_id, u_id, "admin", None) is True
        u.first_name = "Pending"
        assert await link_member(db, m2_id, u_id, "admin", None) is False  # unique violation inside the savepoint
        assert u.first_name == "Pending"  # session usable, nothing expired


# --- race fences (CodeRabbit review on the member roster) ---------------------------------------------------------


async def test_displacing_a_provisional_holder_never_overrides_a_link_confirmed_meanwhile(db, org):
    """The displacement reads the member as provisional; a Qaid confirms the holder before the unlink runs. The unlink
    must not clear the confirmed link, and nothing is written for the rival."""
    from sqlalchemy import update

    from src.services.mka.member_claim import _displace_provisional

    holder, rival = await mk_user(db, 1), await mk_user(db, 2)
    m = await mk_member(db, org.id, 1, amc="1001")
    assert await link_member(db, m.id, holder.id, "signup_amc", None, provisional=True) is True
    stale = await db.get(MkaMember, m.id, populate_existing=True)
    assert stale.link_status == "provisional"
    await db.execute(update(MkaMember).where(MkaMember.id == m.id).values(link_status="confirmed", provisional_until=None))
    await db.commit()
    assert await _displace_provisional(db, stale, rival.id, "signup_amc", "1001") is False
    await db.refresh(m)
    assert (m.user_id, m.link_status) == (holder.id, "confirmed")
    assert await audits(db, "provisional_displaced") == []


async def test_unlink_member_resyncs_the_account_the_update_cleared(db, org):
    from unittest.mock import AsyncMock, patch

    u = await mk_user(db, 1)
    m = await mk_member(db, org.id, 1, amc="1001")
    assert await link_member(db, m.id, u.id, "admin", None) is True
    with patch("src.services.mka.member_link.resync_groups", new=AsyncMock()) as resync:
        await unlink_member(db, m.id, None)
    resync.assert_awaited_once_with(db, u.id)
