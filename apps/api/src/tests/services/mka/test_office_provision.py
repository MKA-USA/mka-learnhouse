"""MKA fork: office-account provisioning (owner decision 2026-12-19). Synthetic ``office.test`` data only."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Request
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlmodel import select

from src.db.courses.courses import Course
from src.db.mka_automation import MkaAutomationEvent
from src.db.mka_compliance import MkaComplianceExpected
from src.db.mka_user_attributes import MkaUserAttributes
from src.db.organization_config import OrganizationConfig
from src.db.trail_runs import TrailRun
from src.db.user_organizations import UserOrganization
from src.db.usergroup_user import UserGroupUser
from src.db.users import User
from src.services.auth.utils import signWithGoogle
from src.services.mka import attributes as attrs
from src.services.mka import automation_enroll as enroll
from src.services.mka import course_audience as ca
from src.services.mka import office_provision as op
from src.tests.routers.mka_compliance_world import add_user
from src.tests.services.mka.test_automation_enroll import make_cycle

TODAY = "2026-11-05"
QAID = "qaid.albany@office.test"
NAZIM = "tabligh.albany@office.test"
OUTSIDE = "someone@elsewhere.test"
PERSON = "Zed Q. Personname"
NOW = str(datetime.now())


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "office.test")
    for f in ("MKA_AUTOMATION_ENABLED", "MKA_AUTOENROLL_ENABLED", "MKA_IDENTITY_SYNC_ENABLED", "MKA_COURSE_AUDIENCE_ENABLED"):
        monkeypatch.setenv(f, "true")
    monkeypatch.setenv("MKA_IDENTITY_SYNC_ORG_IDS", "1")
    monkeypatch.setattr(enroll.compliance, "today", lambda: TODAY)
    rules = attrs.get_rules()  # let the parser recognise the synthetic domain like mkausa.org
    monkeypatch.setitem(rules.domains, "office.test", rules.domains["mkausa.org"])


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def world(db, org):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"}, creation_date=NOW, update_date=NOW))
    cyc = await make_cycle(db, org.id, 100)
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=cyc.id, email=QAID, department="", level="local", majlis="Albany",
                                 region="Northeast", role_title="Qaid", person_name=PERSON))
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=cyc.id, email=NAZIM, department="tabligh", level="local",
                                 majlis="Albany", region="Northeast", role_title="Nazim Tabligh", person_name=PERSON))
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=cyc.id, email=OUTSIDE, department="", level="local",
                                 role_title="Qaid"))
    await db.commit()
    return cyc


async def run(db, org, cyc, **kw):
    kw.setdefault("dry_run", False)
    return await op.provision_office_accounts(db, org.id, cyc.id, actor_user_id=1, **kw)


async def user_of(db, email):
    return (await db.execute(select(User).where(func.lower(User.email) == email))).scalars().first()


async def n(db, model):
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


# --- core ---------------------------------------------------------------------------------------------------


async def test_dry_run_writes_nothing(db, org, world):
    res = await run(db, org, world, dry_run=True)
    assert res["dry_run"] and res["candidates"] == 3 and res["would_create"] == 2 and res["created"] == 0
    assert res["skipped"]["not_google_only"] == 1
    assert await n(db, User) == 0 and await n(db, UserOrganization) == 0 and await n(db, MkaAutomationEvent) == 0


async def test_apply_creates_users_and_second_run_creates_none(db, org, world):
    res = await run(db, org, world)
    assert res["created"] == 2 and res["failed"] == 0
    for email in (QAID, NAZIM):
        u = await user_of(db, email)
        assert u.signup_method == op.PROVISION_SIGNUP_METHOD and u.password == "" and u.email_verified is False
        assert u.user_uuid.startswith("user_")
        m = (await db.execute(select(UserOrganization).where(UserOrganization.user_id == u.id))).scalars().one()
        assert m.org_id == org.id and m.role_id == 4
    again = await run(db, org, world)
    assert again["created"] == 0 and again["skipped"]["exists"] == 2
    assert await n(db, User) == 2
    # one audit row per REAL run, no addresses in it
    audits = (await db.execute(select(MkaAutomationEvent).where(MkaAutomationEvent.event == "office_provision"))).scalars().all()
    assert len(audits) == 2 and all("@" not in (a.note or "") for a in audits)


async def test_names_are_the_office_never_the_person(db, org, world):
    await run(db, org, world)
    u = await user_of(db, QAID)
    assert (u.first_name, u.last_name) == ("Qaid", "Albany")
    n2 = await user_of(db, NAZIM)
    assert (n2.first_name, n2.last_name) == ("Nazim Tabligh", "Albany")
    for x in (u, n2):
        assert PERSON.split()[0] not in " ".join(str(v) for v in (x.first_name, x.last_name, x.username, x.bio, x.details, x.profile))


async def test_personal_mailbox_is_not_provisioned(db, org, world):
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=world.id, email="some.person@office.test", level="local", role_title="Qaid"))
    await db.commit()
    res = await run(db, org, world)
    assert await user_of(db, "some.person@office.test") is None and res["skipped"]["not_office_mailbox"] == 1


async def test_national_row_wins_and_last_name_is_empty(db, org, world):
    world_cycle = world
    # the national row's majlis is the holder's home Majlis: it must not reach the office account's name
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=world_cycle.id, email="tabligh@office.test", department="aitmad",
                                 level="national", majlis="South Virginia", role_title="Mohtamim Aitmad"))
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=world_cycle.id, email="tabligh@office.test", department="x",
                                 level="local", majlis="Boston", role_title="Aaa"))
    await db.commit()
    await run(db, org, world)
    u = await user_of(db, "tabligh@office.test")
    assert (u.first_name, u.last_name) == ("Mohtamim Aitmad", "")


async def test_regional_office_is_named_by_region_not_holder_majlis(db, org, world):
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=world.id, email="amoomi.east@office.test", department="amoomi",
                                 level="regional", majlis="Philadelphia", region="East", role_title="Regional Nazim Amoomi"))
    await db.commit()
    await run(db, org, world)
    u = await user_of(db, "amoomi.east@office.test")
    assert (u.first_name, u.last_name) == ("Regional Nazim Amoomi", "East")


def test_office_names_by_level():
    from types import SimpleNamespace as R
    from src.services.mka.office_provision import office_names
    assert office_names(R(level="National", role_title="Mohtamim Amoomi", majlis="South Virginia", region="")) == ("Mohtamim Amoomi", "")
    assert office_names(R(level="regional", role_title="Regional Nazim Amoomi", majlis="Houston", region="Gulf")) == ("Regional Nazim Amoomi", "Gulf")
    assert office_names(R(level="regional", role_title="Regional Qaid", majlis="Houston", region=None)) == ("Regional Qaid", "")
    assert office_names(R(level="local", role_title="Nazim Amoomi", majlis="Albany", region="Northeast")) == ("Nazim Amoomi", "Albany")
    assert office_names(R(level="local", role_title="Qaid", majlis="", region="Northeast")) == ("Qaid", "Northeast")
    assert office_names(R(level=None, role_title="", majlis=None, region=None)) == ("Office", "")


async def test_username_collision_gets_a_suffix(db, org, world):
    await add_user(db, org.id, 90, "someone.else@gmail.test")
    u0 = await db.get(User, 90)
    u0.username = "qaid.albany"
    db.add(u0)
    await db.commit()
    await run(db, org, world)
    assert (await user_of(db, QAID)).username == "qaid.albany2"


async def test_not_google_only_is_skipped_and_empty_config_refuses(db, org, world, monkeypatch):
    res = await run(db, org, world)
    assert await user_of(db, OUTSIDE) is None and res["skipped"]["not_google_only"] == 1
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "")
    with pytest.raises(op.ProvisionRefused) as e:
        await run(db, org, world)
    assert e.value.status_code == 409


async def test_no_mail_no_analytics_no_webhook(db, org, world):
    with patch("src.services.users.users.send_account_creation_email") as a, \
         patch("src.services.users.users.dispatch_webhooks", new=AsyncMock()) as w, \
         patch("src.services.users.users.track", new=AsyncMock()) as t, \
         patch("src.services.users.users.create_user", new=AsyncMock()) as c, \
         patch("src.services.email.pipeline.send_email") as low:  # the lowest-level sender: nothing is mailed at all
        await run(db, org, world)
    assert not a.called and not w.called and not t.called and not c.called and not low.called
    from src.db.mka_automation import MkaAutomationSendLog

    assert await n(db, MkaAutomationSendLog) == 0


async def test_existing_user_and_non_member(db, org, other_org, world):
    await add_user(db, org.id, 50, QAID)  # member
    await add_user(db, None, 51, NAZIM)  # exists, not a member of this org
    before = await n(db, UserOrganization)
    res = await run(db, org, world)
    assert res["created"] == 0 and res["skipped"]["exists"] == 1 and res["skipped"]["exists_not_member"] == 1
    assert await n(db, UserOrganization) == before
    assert (await db.get(User, 51)).signup_method == "google"  # untouched


async def test_member_limit_refuses_whole_batch(db, org, world):
    with patch("src.security.features_utils.resolve.resolve_feature", return_value={"enabled": True, "limit": 1}):
        with pytest.raises(op.ProvisionRefused) as e:
            await run(db, org, world)
    assert e.value.status_code == 409 and e.value.detail["error"] == "member_limit_exceeded" and e.value.detail["to_create"] == 2
    assert await n(db, User) == 0


async def test_provisioned_user_is_proven_grouped_and_enrolled(db, org, world, factory):
    c = Course(id=900, name="Aud", description="d", public=True, published=True, open_to_contributors=False,
               org_id=org.id, course_uuid="course_aud", creation_date=NOW, update_date=NOW)
    db.add(c)
    await db.commit()
    await ca.apply(db, c, "officeholders", "required", None, 1)
    res = await run(db, org, world)
    assert res["created"] == 2 and res["groups_added"] >= 2 and res["enrolled"] >= 2
    u = await user_of(db, QAID)
    row = await db.get(MkaUserAttributes, u.id)
    assert row.verified_hd == "office.test" and row.email_seen == QAID
    assert attrs.is_address_proven(row, u) and row.eff_level == "local" and row.eff_status == "matched"
    group = await ca._managed_group(db, org.id, "course_aud")
    assert (await db.execute(select(UserGroupUser.id).where(UserGroupUser.usergroup_id == group.id, UserGroupUser.user_id == u.id))).first()
    runs = (await db.execute(select(TrailRun.course_id).where(TrailRun.user_id == u.id))).scalars().all()
    assert 101 in runs and 900 in runs  # cycle general course (auto-enrol) + required audience course
    nz = await user_of(db, NAZIM)
    assert 102 in (await db.execute(select(TrailRun.course_id).where(TrailRun.user_id == nz.id))).scalars().all()  # tabligh dept course


async def test_one_failure_does_not_abort_the_rest(db, org, world):
    real = attrs.refresh_attributes

    async def flaky(d, user, **kw):
        if user.email == QAID:
            raise RuntimeError("boom")
        return await real(d, user, **kw)

    with patch.object(attrs, "refresh_attributes", flaky):
        res = await run(db, org, world)
    assert res["created"] == 1 and res["failed"] == 1
    assert res["errors"][0]["email"] == "qa…@office.test" and "boom" not in str(res["errors"])
    assert await user_of(db, QAID) is None and await user_of(db, NAZIM) is not None


async def test_limit_param_caps_creations(db, org, world):
    res = await run(db, org, world, limit=1)
    assert res["created"] == 1 and res["skipped"]["over_limit_param"] == 1


# --- proof rule -----------------------------------------------------------------------------------------------


async def _proof(db, org, cyc, signup, email, *, on_roster=True):
    await add_user(db, org.id, 70, email, signup=signup)
    if on_roster:
        db.add(MkaComplianceExpected(org_id=org.id, cycle_id=cyc.id, email=email, department="", level="local",
                                     majlis="Albany", region="Northeast", role_title="Qaid"))
        await db.commit()
    u = await db.get(User, 70)
    row, _ = await attrs.refresh_attributes(db, u)
    return u, row


async def test_proof_applies_to_provisioned_google_only_on_roster(db, org, world):
    u, row = await _proof(db, org, world, op.PROVISION_SIGNUP_METHOD, "qaid.boston@office.test")
    assert row is not None and attrs.is_address_proven(row, u)


@pytest.mark.parametrize("signup", ["email", "admin_api", None, "invite_link"])
async def test_proof_does_not_apply_to_other_signup_methods(db, org, world, signup):
    u, row = await _proof(db, org, world, signup, "qaid.boston@office.test")
    assert row is None or not attrs.is_address_proven(row, u)


async def test_proof_not_on_non_google_only_domain(db, org, world):
    u, row = await _proof(db, org, world, op.PROVISION_SIGNUP_METHOD, "qaid.boston@elsewhere.test")
    assert row is None or not attrs.is_address_proven(row, u)


async def test_proof_not_when_email_missing_from_roster(db, org, world):
    u, row = await _proof(db, org, world, op.PROVISION_SIGNUP_METHOD, "qaid.boston@office.test", on_roster=False)
    assert row is None or not attrs.is_address_proven(row, u)


async def test_proof_not_when_rostered_only_in_another_org(db, org, other_org, world):
    from src.db.mka_compliance import MkaComplianceCycle
    from datetime import date

    c2 = MkaComplianceCycle(org_id=other_org.id, label="2026-27", starts_on=date(2026, 11, 1), deadline_on=date(2026, 12, 1))
    db.add(c2)
    await db.commit()
    db.add(MkaComplianceExpected(org_id=other_org.id, cycle_id=c2.id, email="qaid.boston@office.test", level="local", role_title="Qaid"))
    await db.commit()
    await add_user(db, org.id, 70, "qaid.boston@office.test", signup=op.PROVISION_SIGNUP_METHOD)
    u = await db.get(User, 70)
    row, _ = await attrs.refresh_attributes(db, u)
    assert row is None or not attrs.is_address_proven(row, u)


async def test_recompute_includes_provisioned_users(db, org, world):
    await run(db, org, world)
    await db.execute(MkaUserAttributes.__table__.delete())
    await db.commit()
    res = await attrs.recompute_users(db, org_id=org.id)
    assert res["processed"] == 2 and res["created"] == 2


# --- first Google login -----------------------------------------------------------------------------------------


async def test_google_login_enters_the_provisioned_account_and_keeps_groups(db, org, world):
    c = Course(id=900, name="Aud", description="d", public=True, published=True, open_to_contributors=False,
               org_id=org.id, course_uuid="course_aud", creation_date=NOW, update_date=NOW)
    db.add(c)
    await db.commit()
    await ca.apply(db, c, "officeholders", "required", None, 1)
    await run(db, org, world)
    before = await user_of(db, QAID)
    uid = before.id
    groups = sorted((await db.execute(select(UserGroupUser.usergroup_id).where(UserGroupUser.user_id == uid))).scalars().all())
    assert groups
    request = Request({"type": "http", "method": "POST", "headers": [], "client": ("127.0.0.1", 0)})
    payload = {"sub": "s", "email": QAID.upper(), "email_verified": True, "hd": "office.test"}
    with patch("src.services.auth.utils.get_google_user_info", new=AsyncMock(return_value=payload)), \
         patch("src.services.auth.utils.update_login_info", new=AsyncMock(return_value=None)), \
         patch("src.services.auth.utils.record_audit_event", new=AsyncMock()):
        out = await signWithGoogle(request, "tok", QAID, None, None, db)
    assert out.id == uid and await n(db, User) == 2
    u = await user_of(db, QAID)
    assert u.signup_method == op.PROVISION_SIGNUP_METHOD and u.email_verified is True and u.password == ""
    after = sorted((await db.execute(select(UserGroupUser.usergroup_id).where(UserGroupUser.user_id == uid))).scalars().all())
    assert after == groups
    row = await db.get(MkaUserAttributes, uid)
    assert attrs.is_address_proven(row, u) and row.eff_level == "local"
    # a consumer Google account (no hd) is still refused
    from fastapi import HTTPException

    with patch("src.services.auth.utils.get_google_user_info", new=AsyncMock(return_value={**payload, "hd": None})):
        with pytest.raises(HTTPException) as e:
            await signWithGoogle(request, "tok", QAID, None, None, db)
    assert e.value.status_code == 403


# --- I1: API-token sessions ---------------------------------------------------------------------------------------


def _token(org_id):
    from src.db.users import APITokenUser

    return APITokenUser(org_id=org_id, rights={"users": {"action_update": True}})


async def test_token_mint_is_refused_for_google_only_accounts_but_not_others(db, org, world):
    from fastapi import HTTPException

    from src.services.admin.admin import issue_embed_session, issue_user_token

    await run(db, org, world)
    office = await user_of(db, QAID)
    await add_user(db, org.id, 80, "general.member@gmail.test", signup="email")
    for mint in (issue_user_token, issue_embed_session):
        with pytest.raises(HTTPException) as e:
            await mint(_token(org.id), office.id, db)
        assert e.value.status_code == 403
        assert (await mint(_token(org.id), 80, db))["user_id"] == 80  # general membership is unchanged


# --- I2: synthetic proof fails closed -----------------------------------------------------------------------------


async def test_proof_of_a_never_entered_account_dies_with_the_google_only_config(db, org, world, monkeypatch):
    await run(db, org, world)
    u = await user_of(db, QAID)
    row = await db.get(MkaUserAttributes, u.id)
    assert attrs.is_address_proven(row, u) and not attrs.is_stale(row, u)
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "other.test")
    assert not attrs.is_address_proven(row, u) and attrs.is_stale(row, u)
    assert not attrs.is_address_proven(row, type("S", (), {"id": u.id, "email": u.email})())  # bare snapshot too
    # a refresh / recompute cannot revive it from the stored row either
    row2, _ = await attrs.refresh_attributes(db, u)
    await db.commit()
    assert not attrs.is_address_proven(row2, u)
    await attrs.recompute_users(db, org_id=org.id)
    assert not attrs.is_address_proven(await db.get(MkaUserAttributes, u.id), u)


async def test_proof_after_a_real_google_login_survives_the_config(db, org, world, monkeypatch):
    await run(db, org, world)
    u = await user_of(db, QAID)
    row, _ = await attrs.refresh_attributes(db, u, proof_hd="office.test")  # what the login hook does
    await db.commit()
    assert attrs.SYNTHETIC_FLAG not in (row.derived.get("flags") or [])
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "other.test")
    assert attrs.is_address_proven(row, u)  # hd-checked evidence, same as any Google signup


# --- I3: repair, batching, hook failures, per-chunk audit ---------------------------------------------------------------


async def test_rerun_repairs_accounts_whose_hooks_did_not_run(db, org, world, monkeypatch):
    for f in ("MKA_AUTOENROLL_ENABLED", "MKA_IDENTITY_SYNC_ENABLED", "MKA_COURSE_AUDIENCE_ENABLED"):
        monkeypatch.setenv(f, "false")
    first = await run(db, org, world)
    assert first["created"] == 2 and first["enrolled"] == 0
    for f in ("MKA_AUTOENROLL_ENABLED", "MKA_IDENTITY_SYNC_ENABLED", "MKA_COURSE_AUDIENCE_ENABLED"):
        monkeypatch.setenv(f, "true")
    dry = await run(db, org, world, dry_run=True)
    assert dry["would_repair"] == 2 and dry["would_create"] == 0
    second = await run(db, org, world)
    assert second["created"] == 0 and second["repaired"] == 2 and second["enrolled"] >= 2
    third = await run(db, org, world)
    assert third["repaired"] == 0 and third["skipped"]["exists"] == 2


async def test_hook_failures_are_counted(db, org, world):
    from src.services.mka import identity_sync as isync

    async def boom(factory, snap):
        raise RuntimeError("x")

    with patch.object(isync, "_run", boom):
        res = await run(db, org, world)
    assert res["created"] == 2 and res["hooks_failed"] == 2


async def test_limit_batches_and_audit_row_per_chunk(db, org, world):
    a = await run(db, org, world, limit=1)
    b = await run(db, org, world, limit=1)
    c = await run(db, org, world, limit=1)
    assert (a["created"], b["created"], c["created"]) == (1, 1, 0)
    audits = (await db.execute(select(MkaAutomationEvent).where(MkaAutomationEvent.event == "office_provision"))).scalars().all()
    assert len(audits) == 3 and all("@" not in (x.note or "") for x in audits)


async def test_refused_paths_for_provisioned_accounts(db, org, world):
    """Password login / magic link / reset stay blocked for this account shape (the mechanism is google-only by email)."""
    from fastapi import HTTPException

    from src.services.auth.mka_google_only import block_non_google_auth

    await run(db, org, world)
    with pytest.raises(HTTPException) as e:
        block_non_google_auth((await user_of(db, QAID)).email)
    assert e.value.status_code == 403


# --- round 2 -----------------------------------------------------------------------------------------------------------


async def test_clearing_the_roster_ends_synthetic_proof_only(db, org, world):
    from src.services.mka import compliance_import as imp

    await run(db, org, world)
    entered = await user_of(db, NAZIM)
    entered_row, _ = await attrs.refresh_attributes(db, entered, proof_hd="office.test")  # a real Google login for this one
    await db.commit()
    assert attrs.SYNTHETIC_FLAG not in (entered_row.derived.get("flags") or [])
    u = await user_of(db, QAID)
    assert attrs.is_address_proven(await db.get(MkaUserAttributes, u.id), u)
    assert await imp.clear_expected(db, org.id, world) == 3
    assert not attrs.is_address_proven(await db.get(MkaUserAttributes, u.id), u)  # synthetic: gone with the roster
    assert attrs.is_address_proven(await db.get(MkaUserAttributes, entered.id), entered)  # hd-verified: independent of the roster
    # a re-import re-proves the never-entered account on the next refresh
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=world.id, email=QAID, department="", level="local", majlis="Albany",
                                 region="Northeast", role_title="Qaid"))
    await db.commit()
    row, _ = await attrs.refresh_attributes(db, u)
    await db.commit()
    assert attrs.is_address_proven(row, u)


async def test_repair_when_only_one_hook_result_is_missing(db, org, world):
    from sqlalchemy import delete as sa_delete

    c = Course(id=900, name="Aud", description="d", public=True, published=True, open_to_contributors=False,
               org_id=org.id, course_uuid="course_aud", creation_date=NOW, update_date=NOW)
    db.add(c)
    await db.commit()
    await ca.apply(db, c, "officeholders", "required", None, 1)
    await run(db, org, world)
    q, z = await user_of(db, QAID), await user_of(db, NAZIM)
    await db.execute(sa_delete(TrailRun).where(TrailRun.user_id == q.id))  # groups ok, enrolment failed
    await db.execute(sa_delete(UserGroupUser).where(UserGroupUser.user_id == z.id))  # enrolled, groups failed
    await db.commit()
    dry = await run(db, org, world, dry_run=True)
    assert dry["would_repair"] == 2
    res = await run(db, org, world)
    assert res["repaired"] == 2
    assert (await db.execute(select(TrailRun.id).where(TrailRun.user_id == q.id))).first()
    assert (await db.execute(select(UserGroupUser.id).where(UserGroupUser.user_id == z.id))).first()


async def test_chunk_audit_row_is_committed_with_the_accounts(db, org, world):
    with patch.object(op, "_post_create", new=AsyncMock(side_effect=RuntimeError("killed"))):
        with pytest.raises(RuntimeError):
            await run(db, org, world)
    assert await user_of(db, QAID) is not None
    audits = (await db.execute(select(MkaAutomationEvent).where(MkaAutomationEvent.event == "office_provision"))).scalars().all()
    assert len(audits) == 1 and '"created": 2' in audits[0].note and "@" not in audits[0].note
    done = await run(db, org, world)  # healed on the next call; the pending row got replaced by real counts on a normal run
    assert done["repaired"] == 2


# --- round 3 -----------------------------------------------------------------------------------------------------------


async def test_cursor_walks_all_repair_candidates_with_limit_one(db, org, world, monkeypatch):
    for f in ("MKA_AUTOENROLL_ENABLED", "MKA_IDENTITY_SYNC_ENABLED", "MKA_COURSE_AUDIENCE_ENABLED"):
        monkeypatch.setenv(f, "false")
    await run(db, org, world)  # two accounts, hooks never ran: both are stuck repair candidates
    for f in ("MKA_AUTOENROLL_ENABLED", "MKA_IDENTITY_SYNC_ENABLED", "MKA_COURSE_AUDIENCE_ENABLED"):
        monkeypatch.setenv(f, "true")
    ids = sorted([(await user_of(db, QAID)).id, (await user_of(db, NAZIM)).id])
    first = await run(db, org, world, limit=1)
    assert first["repaired"] == 1 and first["next_cursor"] == ids[0] and first["repair_remaining"] == 1
    second = await run(db, org, world, limit=1, cursor=first["next_cursor"])
    assert second["repaired"] == 1 and second["next_cursor"] is None and second["repair_remaining"] == 0
    # the second call really processed the SECOND user: both are fixed now
    for uid in ids:
        assert (await db.execute(select(TrailRun.id).where(TrailRun.user_id == uid))).first()
    done = await run(db, org, world, limit=1, cursor=second["next_cursor"])
    assert done["repaired"] == 0 and done["next_cursor"] is None


async def test_creations_filling_the_limit_keep_the_cursor_open(db, org, world):
    res = await run(db, org, world, limit=1)
    assert res["created"] == 1 and res["next_cursor"] is None  # nothing to repair yet
    res = await run(db, org, world, dry_run=True, limit=1)
    assert res["would_create"] == 1


async def test_no_usage_is_recorded_when_the_chunk_never_commits(db, org, world):
    """(SQLite's driver commits at SAVEPOINT release, so rollback of the accounts cannot be asserted here; usage ordering can.)"""
    seen = []

    async def spy(feature, org_id, session):
        seen.append(1)

    with patch("src.security.features_utils.usage.increase_feature_usage", new=spy), \
         patch.object(op, "_audit", side_effect=RuntimeError("before commit")):
        with pytest.raises(RuntimeError):
            await run(db, org, world)
    assert seen == []


async def test_usage_is_recorded_after_the_chunk_commit(db, org, world):
    seen = []

    async def spy(feature, org_id, session):
        seen.append(await n(session, MkaAutomationEvent))  # the chunk's audit row is already committed with the accounts

    with patch("src.security.features_utils.usage.increase_feature_usage", new=spy):
        await run(db, org, world)
    assert len(seen) == 2 and all(c >= 1 for c in seen)
