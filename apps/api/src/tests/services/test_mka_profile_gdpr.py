"""MKA fork: GDPR anonymize/export cover the Majlis profile."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import select

from src.db.mka_user_profile import MkaUserProfile
from src.services.admin.admin import anonymize_user, export_user_data
from src.services.users.mka_profile import MkaProfileIn, profile_status, upsert_profile
from src.tests.services.test_admin_service_extra import (
    _add_user_to_org,
    _create_user,
    _make_token_user,
)


async def _count(db, user_id):
    rows = (
        await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == user_id))
    ).scalars().all()
    return len(rows)


@pytest.mark.asyncio
async def test_anonymize_deletes_profile_and_frees_amc_id(db, org, user_role):
    token_user = _make_token_user(org.id)
    victim = await _create_user(db, user_id=201, username="gd201", email="gd201@test.com")
    other = await _create_user(db, user_id=202, username="gd202", email="gd202@test.com")
    await _add_user_to_org(db, victim, org, role_id=user_role.id)
    victim_id, other_id = victim.id, other.id
    await upsert_profile(
        db, victim_id,
        MkaProfileIn(majlis="Zion", mobile="7032340142", amc_id="4242", tanzeem="tifl"),
        actor="admin",  # self never writes amc_id (roster owns it)
    )
    assert await _count(db, victim_id) == 1

    with patch("src.services.admin.admin.dispatch_webhooks", new_callable=AsyncMock):
        await anonymize_user(token_user, victim_id, db)

    assert await _count(db, victim_id) == 0
    # the former AMC ID is reusable by someone else
    await upsert_profile(db, other_id, MkaProfileIn(majlis="Seattle", amc_id="4242"), actor="admin")
    assert (await profile_status(db, other_id))["amc_id"] == "4242"


@pytest.mark.asyncio
async def test_anonymize_without_profile_still_works(db, org, user_role):
    token_user = _make_token_user(org.id)
    u = await _create_user(db, user_id=203, username="gd203", email="gd203@test.com")
    await _add_user_to_org(db, u, org, role_id=user_role.id)
    with patch("src.services.admin.admin.dispatch_webhooks", new_callable=AsyncMock):
        result = await anonymize_user(token_user, u.id, db)
    assert "anonymized" in result["detail"].lower()


@pytest.mark.asyncio
async def test_export_includes_profile(db, org, user_role):
    token_user = _make_token_user(org.id)
    u = await _create_user(db, user_id=204, username="gd204", email="gd204@test.com")
    await _add_user_to_org(db, u, org, role_id=user_role.id)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", mobile="7032340142", amc_id="55"), actor="admin")
    data = await export_user_data(token_user, u.id, db)
    assert data["mka_profile"]["majlis"] == "Zion"
    assert data["mka_profile"]["mobile"] == "+17032340142"
    assert data["mka_profile"]["amc_id"] == "55"


@pytest.mark.asyncio
async def test_export_without_profile_has_incomplete_marker(db, org, user_role):
    token_user = _make_token_user(org.id)
    u = await _create_user(db, user_id=205, username="gd205", email="gd205@test.com")
    await _add_user_to_org(db, u, org, role_id=user_role.id)
    data = await export_user_data(token_user, u.id, db)
    assert data["mka_profile"] == {"complete": False}


# ---- member roster (spec 2026-12-16 Privacy) ------------------------------------------------------------------

from src.db.mka_member import (  # noqa: E402
    MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberClaimToken, utcnow,
)
from src.services.mka import automation_gdpr as _gdpr  # noqa: E402
from src.services.mka.members_import import parse_salesforce_csv, run_import  # noqa: E402
from src.tests.services.mka.test_members_import import make_csv, row as import_row  # noqa: E402


def _member(org_id, n, user_id=None, **kw):
    base = dict(org_id=org_id, sf_contact_id=f"003{n:015d}", amc_id=str(900 + n), first_name=f"Synth{n}",
                last_name=f"Person{n}", sf_email=f"synth{n}@example.invalid", majlis="Chicago", region="Midwest",
                tanzeem="Khuddam", sf_status="Active", active=True, user_id=user_id)
    base.update(kw)
    return MkaMember(**base)


async def _roster_world(db, org, user_role):
    victim = await _create_user(db, user_id=410, username="gd410", email="gd410@test.com")
    other = await _create_user(db, user_id=411, username="gd411", email="gd411@test.com")
    await _add_user_to_org(db, victim, org, role_id=user_role.id)
    await _add_user_to_org(db, other, org, role_id=user_role.id)
    mine = _member(org.id, 1, 410, link_status="provisional", provisional_until=utcnow(), claim_method="signup_amc", owner_notice="sent")
    theirs, free = _member(org.id, 2, 411), _member(org.id, 3)
    db.add_all([mine, theirs, free])
    await db.commit()
    for m in (mine, theirs, free):
        await db.refresh(m)
    db.add_all([
        MkaMemberClaim(org_id=org.id, member_id=mine.id, user_id=410, source="signup_amc", status="approved"),
        MkaMemberClaim(org_id=org.id, member_id=free.id, user_id=410, source="profile_gate", status="pending"),
        MkaMemberClaim(org_id=org.id, member_id=free.id, user_id=411, source="profile_gate", status="pending"),
        MkaMemberClaimToken(jti="j-mine", member_id=mine.id, claim_epoch=0, expires_at=utcnow()),
        MkaMemberClaimToken(jti="j-free", member_id=free.id, claim_epoch=0, expires_at=utcnow()),
        MkaMemberAudit(org_id=org.id, member_id=mine.id, user_id=410, action="link", actor_user_id=1),
        MkaMemberAudit(org_id=org.id, member_id=theirs.id, user_id=411, action="link", actor_user_id=1),
    ])
    await db.commit()
    return victim, mine, theirs, free


@pytest.mark.asyncio
async def test_scrub_unlinks_member_and_keeps_roster_row(db, org, user_role):
    victim, mine, theirs, free = await _roster_world(db, org, user_role)
    mine_id, theirs_id, free_id = mine.id, theirs.id, free.id
    epoch_before = mine.claim_epoch

    counts = await _gdpr.scrub_user_records(db, 410)
    await db.commit()

    assert counts["member"] == 1 and counts["member_claims"] == 2
    db.expire_all()
    kept = await db.get(MkaMember, mine_id)
    assert kept is not None and kept.user_id is None and kept.claimed_at is None and kept.claim_method is None
    assert kept.link_status is None and kept.provisional_until is None and kept.owner_notice is None  # a scrubbed provisional link is not left half-set
    assert kept.claim_epoch == epoch_before + 1 and kept.active is True and kept.last_name == "Person1"
    assert (await db.get(MkaMember, theirs_id)).user_id == 411  # others untouched
    assert (await db.get(MkaMember, free_id)) is not None
    claims = (await db.execute(select(MkaMemberClaim))).scalars().all()
    assert [(c.member_id, c.user_id) for c in claims] == [(free_id, 411)]
    assert [t.jti for t in (await db.execute(select(MkaMemberClaimToken))).scalars().all()] == ["j-free"]
    audits = (await db.execute(select(MkaMemberAudit).order_by(MkaMemberAudit.id))).scalars().all()
    assert [(a.member_id, a.user_id, a.actor_user_id) for a in audits] == [(mine_id, None, 1), (theirs_id, 411, 1)]


@pytest.mark.asyncio
async def test_scrub_without_member_is_a_noop_for_roster(db, org, user_role):
    u = await _create_user(db, user_id=412, username="gd412", email="gd412@test.com")
    await _add_user_to_org(db, u, org, role_id=user_role.id)
    counts = await _gdpr.scrub_user_records(db, 412)
    assert counts["member"] == 0 and counts["member_claims"] == 0


@pytest.mark.asyncio
async def test_reimport_after_scrub_keeps_member_unlinked_and_active(db, org, user_role):
    victim, mine, *_ = await _roster_world(db, org, user_role)
    mine_id, amc = mine.id, mine.amc_id
    await _gdpr.scrub_user_records(db, 410)
    await db.commit()

    report = await run_import(
        db, org.id, parse_salesforce_csv(make_csv([import_row(1, amc=amc)])), apply=True, partial=True, actor_user_id=1
    )
    db.expire_all()
    again = await db.get(MkaMember, mine_id)
    assert again is not None and again.user_id is None and again.active is True


@pytest.mark.asyncio
async def test_export_includes_member_row(db, org, user_role):
    victim, mine, theirs, free = await _roster_world(db, org, user_role)
    out = await _gdpr.export_user_records(db, 410)
    assert [m["sf_contact_id"] for m in out["member"]] == [mine.sf_contact_id]
    assert out["member"][0]["last_name"] == "Person1"
    assert sorted(c["status"] for c in out["member_claims"]) == ["approved", "pending"]
    flat = repr(out)
    assert theirs.sf_contact_id not in flat and "Person2" not in flat  # no other member's data


@pytest.mark.asyncio
async def test_scrub_nulls_token_and_decision_references(db, org):
    from src.services.mka.automation_gdpr import _scrub_member

    m = _member(org.id, 77)
    db.add(m)
    await db.flush()
    db.add(MkaMemberClaimToken(jti="j-ref", member_id=m.id, claim_epoch=0, issued_by=901, used_by=901, expires_at=datetime(2030, 1, 1)))
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=902, status="rejected", source="signup_amc", decided_by=901))
    await db.flush()
    await _scrub_member(db, 901)
    tok = (await db.execute(select(MkaMemberClaimToken).where(MkaMemberClaimToken.jti == "j-ref"))).scalar_one()
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.user_id == 902))).scalar_one()
    assert tok.issued_by is None and tok.used_by is None and claim.decided_by is None
