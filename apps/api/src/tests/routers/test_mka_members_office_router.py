"""MKA fork: an office account never holds a roster membership (synthetic data only).

Covers the office-account guard end to end: ``is_office_account`` (flag + parser fallback), ``link_member``, self-claim,
claim-link redeem (token stays usable), import automatch, Qaid approve / admin link (409) and the retention-run report."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from starlette.requests import Request

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberClaimToken
from src.db.mka_user_attributes import MkaUserAttributes
from src.db.organization_config import OrganizationConfig
from src.services.mka import member_claim_token as mct
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.services.mka.member_claim import _add_pending, automatch, claim_by_amc
from src.services.mka.member_link import link_member
from src.services.mka.member_office import OfficeAccountError, is_office_account, office_user_ids
from src.services.mka.member_retention import count_office_linked, purge_expired
from src.tests.routers.test_mka_members_import_router import session_client
from src.tests.services.mka.test_member_claim_token import mk_member, mk_user

OFFICE_EMAIL = "it@mkausa.org"  # parses as an officeholder mailbox (national staff)
OFFICE_MESSAGE = "This is an office account. Claim your membership from your personal account."
BASE = "/api/v1/mka/members"
SCOPE_PATCH = "src.services.mka.member_claim_token.resolve_scope"
ROUTER_SCOPE_PATCH = "src.routers.mka_members.resolve_scope"
RL_PATCH = "src.services.mka.member_claim_token.check_rate_limit"
CLAIM_RL = "src.services.mka.member_claim.check_rate_limit"


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user, monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    with patch(RL_PATCH, return_value=(True, 1, 60)), patch(CLAIM_RL, return_value=(True, 1, 60)), patch(
        "src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()
    ):
        yield


def request() -> Request:
    return Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b"", "client": ("8.8.8.8", 1)})


async def office_user(db, org, n: int, verified=True):
    u = await mk_user(db, org.id, n, verified=verified)
    u.email = OFFICE_EMAIL
    u.username = f"office{n}"
    await db.commit()
    return u


async def personal_user(db, org, n: int, verified=True):
    return await mk_user(db, org.id, n, verified=verified)


async def put_flag(db, user, flag):
    db.add(MkaUserAttributes(user_id=user.id, email_seen=user.email, derived={}, rules_version="1", effective={}, eff_is_officeholder=flag))
    await db.commit()


def fake_scopes(by_user: dict):
    async def fake(req, user, org_id, org_slug, db):
        return by_user[user.id] if user.id in by_user else await real_resolve_scope(req, user, org_id, org_slug, db)
    return fake


def qaid(org_id, uid):
    return Scope("filtered", org_id, "attribute_filter", uid, filter_field="majlis", filter_value="Dallas")


async def fresh_member(db, m):
    mid = m if isinstance(m, int) else m.id
    return (await db.execute(select(MkaMember).where(MkaMember.id == mid).execution_options(populate_existing=True))).scalars().one()


# --- the test -------------------------------------------------------------------------------------------------------


async def test_flag_true_is_office_even_for_a_personal_looking_email(db, org):
    u = await personal_user(db, org, 1)
    await put_flag(db, u, True)
    assert await is_office_account(db, u.id) is True


async def test_flag_false_wins_over_the_parser(db, org):
    u = await office_user(db, org, 2)  # the address parses as office ...
    await put_flag(db, u, False)  # ... but the stored effective flag (an admin override) says no
    assert await is_office_account(db, u.id) is False


async def test_null_flag_and_missing_row_fall_back_to_the_parser(db, org):
    nullflag, norow, personal = await office_user(db, org, 3), await office_user(db, org, 4), await personal_user(db, org, 5)
    await put_flag(db, nullflag, None)
    await put_flag(db, personal, None)
    assert await is_office_account(db, nullflag.id) is True
    assert await is_office_account(db, norow.id) is True
    assert await is_office_account(db, personal.id) is False
    assert await is_office_account(db, 987654) is False  # unknown account
    assert await office_user_ids(db, [nullflag.id, norow.id, personal.id]) == {nullflag.id, norow.id}


async def test_ambiguous_officeholder_counts_as_office(db, org):
    u = await personal_user(db, org, 6)
    u.email = "qaid.nowhere@mkausa.org"  # a role mailbox the rules cannot place: ambiguous, is_officeholder=True
    await db.commit()
    from src.services.mka.attributes import get_rules
    from src.services.mka.identity_parser import parse_identity

    parsed = parse_identity(u.email, get_rules())
    if parsed.is_officeholder is not True:
        pytest.skip("rules version has no ambiguous mailbox for this fixture")
    assert await is_office_account(db, u.id) is True


async def test_link_member_refuses_an_office_account_and_writes_nothing(db, org):
    o, p = await office_user(db, org, 7), await personal_user(db, org, 8)
    m = await mk_member(db, org.id, 1)
    with pytest.raises(OfficeAccountError):
        await link_member(db, m.id, o.id, "admin", None)
    assert (await fresh_member(db, m)).user_id is None
    assert await link_member(db, m.id, p.id, "admin", None) is True  # a personal account is unaffected
    assert (await fresh_member(db, m)).user_id == p.id


async def test_self_claim_from_office_creates_no_link_or_claim_and_is_not_an_oracle(db, org):
    o = await office_user(db, org, 9)
    m = await mk_member(db, org.id, 1)
    m.amc_id = "1001"
    await db.commit()
    known = await claim_by_amc(db, request(), o, "1001", "profile_gate")
    unknown = await claim_by_amc(db, request(), o, "9999", "signup_amc")
    assert known == unknown == "office_account"
    assert (await fresh_member(db, m)).user_id is None
    assert (await db.execute(select(MkaMemberClaim))).scalars().all() == []
    rows = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "claim_refused"))).scalars().all()
    assert len(rows) == 2 and all(r.reason.startswith("office_account amc=***") for r in rows)
    assert not any("1001" in (r.reason or "") for r in rows)  # masked: no AMC beyond the tail helper


async def test_self_claim_from_a_personal_account_is_unchanged(db, org):
    p = await personal_user(db, org, 10)
    p.last_name = "L"
    m = await mk_member(db, org.id, 1)
    m.amc_id = "1001"
    await db.commit()
    assert await claim_by_amc(db, request(), p, "1001", "profile_gate") is None
    assert (await fresh_member(db, m)).user_id == p.id


async def test_redeem_from_office_is_refused_and_the_token_is_not_consumed(db, org, admin_user):
    o, p = await office_user(db, org, 11), await personal_user(db, org, 12)
    m = await mk_member(db, org.id, 1)
    token, _ = await mct.mint_token(db, m, admin_user.id)
    scopes = {admin_user.id: Scope("all", org.id, "admin_role", admin_user.id)}
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes)):
        assert await mct.redeem(db, token, o) is False
        row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
        assert row.used_at is None and row.used_by is None
        assert (await fresh_member(db, m)).user_id is None
        assert await mct.redeem(db, token, p) is True  # the member redeems it from the personal account
    assert (await fresh_member(db, m)).user_id == p.id


async def post_redeem(db, uid, token):
    with patch(SCOPE_PATCH, side_effect=fake_scopes({})), patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes({})):
        async with session_client(db, uid) as c:
            return await c.post(f"{BASE}/claim/redeem", json={"token": token})


async def test_redeem_endpoint_answers_office_the_same_for_any_token(db, org, admin_user):
    o, p = await office_user(db, org, 13), await personal_user(db, org, 14)
    m = await mk_member(db, org.id, 1)
    token, _ = await mct.mint_token(db, m, admin_user.id)
    with patch(SCOPE_PATCH, side_effect=fake_scopes({admin_user.id: Scope("all", org.id, "admin_role", admin_user.id)})):
        good = await post_redeem(db, o.id, token)
        junk = await post_redeem(db, o.id, "junk")
        assert good.status_code == junk.status_code == 200
        assert good.json() == junk.json() == {"status": "office_account"}
        assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None
        assert (await post_redeem(db, p.id, token)).json() == {"status": "submitted"}
    assert (await fresh_member(db, m)).user_id == p.id


async def test_automatch_skips_office_accounts_and_counts_them(db, org):
    o, p = await office_user(db, org, 15), await personal_user(db, org, 16)
    o.email = OFFICE_EMAIL
    p.email = "pat@test.invalid"
    m_office = await mk_member(db, org.id, 1)
    m_office.sf_email = OFFICE_EMAIL
    m_personal = await mk_member(db, org.id, 2)
    m_personal.sf_email = "pat@test.invalid"
    await db.commit()
    counts = await automatch(db, org.id)
    assert counts["skipped_office_account"] == 1
    assert counts["linked_by_email"] == 1
    assert (await fresh_member(db, m_office)).user_id is None
    assert (await fresh_member(db, m_personal)).user_id == p.id


async def test_automatch_skips_an_office_account_holding_the_amc(db, org):
    from src.db.mka_user_profile import MkaUserProfile

    o = await office_user(db, org, 17)
    o.last_name = "L"
    m = await mk_member(db, org.id, 1)
    m.amc_id = "1001"
    db.add(MkaUserProfile(user_id=o.id, majlis="Dallas", region="Gulf", tanzeem="khadim", amc_id="1001", created_at="x", updated_at="x"))
    await db.commit()
    counts = await automatch(db, org.id)
    assert counts["skipped_office_account"] == 1
    assert (await fresh_member(db, m)).user_id is None


async def call(db, uid, method, path, scopes=None, **kw):
    with patch(ROUTER_SCOPE_PATCH, side_effect=fake_scopes(scopes or {})):
        async with session_client(db, uid) as c:
            return await getattr(c, method)(f"{BASE}{path}", **kw)


async def test_approve_a_claim_from_an_office_account_is_409_and_reject_still_works(db, org, admin_user):
    o = await office_user(db, org, 18)
    m = await mk_member(db, org.id, 1)
    mid = m.id
    assert await _add_pending(db, org_id=org.id, member_id=m.id, user_id=o.id, source="signup_amc", reason="last_name_match")
    await db.commit()
    claim_id = (await db.execute(select(MkaMemberClaim))).scalars().one().id
    q = await mk_user(db, org.id, 19)
    qid = q.id
    scopes = {qid: qaid(org.id, qid)}
    r = await call(db, qid, "post", f"/claims/{claim_id}/approve", scopes)
    assert r.status_code == 409
    assert r.json()["detail"] == "Office accounts cannot hold a membership; link the member's personal account."
    assert (await fresh_member(db, mid)).user_id is None
    r = await call(db, qid, "post", f"/claims/{claim_id}/reject", scopes)
    assert r.status_code == 200, r.text


async def test_admin_link_to_an_office_account_is_409(db, org, admin_user):
    o = await office_user(db, org, 20)
    m = await mk_member(db, org.id, 1)
    mid, oid, aid = m.id, o.id, admin_user.id
    r = await call(db, aid, "post", f"/{mid}/link", json={"user_id": oid})
    assert r.status_code == 409
    assert r.json()["detail"] == "Office accounts cannot hold a membership; link the member's personal account."
    assert (await fresh_member(db, mid)).user_id is None


async def test_admin_link_to_a_personal_account_still_works(db, org, admin_user):
    p = await personal_user(db, org, 24)
    m = await mk_member(db, org.id, 1)
    mid, pid, aid = m.id, p.id, admin_user.id
    assert (await call(db, aid, "post", f"/{mid}/link", json={"user_id": pid})).status_code == 200
    assert (await fresh_member(db, mid)).user_id == pid


async def test_retention_run_reports_members_linked_to_office_accounts_without_unlinking(db, org):
    o, p = await office_user(db, org, 22), await personal_user(db, org, 23)
    m1, m2 = await mk_member(db, org.id, 1), await mk_member(db, org.id, 2)
    m1.user_id, m2.user_id = o.id, p.id  # a legacy link, written around link_member
    await db.commit()
    assert await count_office_linked(db) == 1
    result = await purge_expired(db, dry_run=True)
    assert result["office_linked_members"] == 1
    assert (await fresh_member(db, m1)).user_id == o.id  # reported, never auto-unlinked


async def test_put_me_answers_office_account_for_an_office_account_whatever_the_amc(db, org):
    from unittest.mock import patch as _p

    from src.routers import mka_profile as r
    from src.services.users.mka_profile import MkaProfileIn

    o = await office_user(db, org, 25)
    p = await personal_user(db, org, 26)
    with _p("src.services.mka.member_claim.check_rate_limit", return_value=(True, 1, 60)):
        for amc in ("1001", "9999"):
            out = await r.api_put_me(
                body=MkaProfileIn(majlis="Seattle", tanzeem="khadim", amc_id=amc), request=request(), current_user=o, db_session=db
            )
            assert out["claim"] == "office_account"
        out = await r.api_put_me(
            body=MkaProfileIn(majlis="Seattle", tanzeem="khadim", amc_id="9999"), request=request(), current_user=p, db_session=db
        )
        assert out["claim"] == "submitted"
