"""MKA fork: Qaid claim link tokens (mint + redeem)."""

import base64
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaimToken, utcnow
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.services.mka import member_claim_token as mct
from src.services.mka.compliance_scope import Scope
from src.services.mka.member_link import unlink_member

SCOPE_PATCH = "src.services.mka.member_claim_token.resolve_scope"
RL_PATCH = "src.services.mka.member_claim_token.check_rate_limit"


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")


async def mk_user(db, org_id, n, *, verified=True, role_id=4):
    u = User(
        username=f"ct{n}", first_name="U", last_name=str(n), email=f"ct{n}@test.invalid", password="x",
        user_uuid=f"user_ct{n}", email_verified=verified,
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    db.add(UserOrganization(user_id=u.id, org_id=org_id, role_id=role_id,
                            creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return u


async def mk_member(db, org_id, n=1, majlis="Dallas", region="Gulf"):
    m = MkaMember(
        org_id=org_id, sf_contact_id=f"003{n:015d}", first_name="F", last_name="L",
        majlis=majlis, region=region, tanzeem="khuddam", sf_status="Active", active=True,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


def qaid_scope(org_id, uid, field="majlis", value="Dallas"):
    return Scope("filtered", org_id, "attribute_filter", uid, filter_field=field, filter_value=value)


def scope_returns(scope):
    async def fake(request, user, org_id, org_slug, db):
        return scope
    return patch(SCOPE_PATCH, side_effect=fake)


async def audits(db, action):
    return (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == action))).scalars().all()


async def reload(db, member):
    await db.refresh(member)
    return member


def test_scope_could_manage_rules():
    m = MkaMember(org_id=1, sf_contact_id="x", majlis="Dallas", region="Gulf", tanzeem="khuddam", sf_status="Active")
    assert mct._scope_could_manage(Scope("all", 1, "superadmin", 1), m)
    assert mct._scope_could_manage(Scope("all", 1, "admin_role", 1), m)
    assert mct._scope_could_manage(qaid_scope(1, 1), m)
    assert mct._scope_could_manage(qaid_scope(1, 1, "region", " gulf "), m)
    assert not mct._scope_could_manage(qaid_scope(1, 1, "majlis", "Austin"), m)
    assert not mct._scope_could_manage(qaid_scope(1, 1, "department", "tabligh"), m)
    assert not mct._scope_could_manage(Scope("all", 1, "org_update_right", 1), m)
    assert not mct._scope_could_manage(Scope("all", 1, "token"), m)
    assert not mct._scope_could_manage(Scope("own", 1, "author", 1), m)
    assert not mct._scope_could_manage(Scope("all", 2, "admin_role", 1), m)  # other org


async def test_mint_without_secret_raises_and_writes_nothing(db, org, monkeypatch):
    monkeypatch.delenv("MKA_MEMBER_CLAIM_SECRET")
    m = await mk_member(db, org.id)
    with pytest.raises(mct.ClaimSecretMissing):
        await mct.mint_token(db, m, 1)
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().all() == []


async def test_redeem_links_once_and_second_is_not_linked(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    b = await mk_user(db, org.id, 3)
    m = await mk_member(db, org.id)
    token, _exp = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
        assert await mct.redeem(db, token, b) is False
    await reload(db, m)
    assert m.user_id == a.id and m.claim_method == "claim_link"
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.used_by == a.id and row.used_at is not None
    assert len(await audits(db, "claim_link_rejected")) == 1


async def test_redeem_expired_rejected(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    row.expires_at = utcnow() - timedelta(seconds=1)
    await db.commit()
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is False
    assert (await reload(db, m)).user_id is None


async def test_redeem_after_unlink_dead(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    b = await mk_user(db, org.id, 3)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
    await unlink_member(db, m.id, actor_user_id=qaid.id)
    await reload(db, m)
    assert m.user_id is None and m.claim_epoch == 1
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, b) is False
    assert (await reload(db, m)).user_id is None


async def test_redeem_epoch_bump_without_link_dead(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    m.claim_epoch += 1
    await db.commit()
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is False
    assert (await reload(db, m)).user_id is None


async def test_redeem_minter_lost_scope_rejected(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id, "majlis", "Austin")):  # moved to another majlis
        assert await mct.redeem(db, token, a) is False
    assert (await reload(db, m)).user_id is None
    assert "minter_lost_scope" in (await audits(db, "claim_link_rejected"))[0].reason


async def test_redeem_requires_email_verified(db, org):
    qaid = await mk_user(db, org.id, 1)
    unverified = await mk_user(db, org.id, 2, verified=False)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, unverified) is False
    assert (await reload(db, m)).user_id is None
    assert "email_not_verified" in (await audits(db, "claim_link_rejected"))[0].reason
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.used_at is None  # recoverable: the token survives


async def test_unverified_then_verified_redeem_succeeds(db, org):
    qaid = await mk_user(db, org.id, 1)
    u = await mk_user(db, org.id, 2, verified=False)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, u) is False
        u.email_verified = True
        await db.commit()
        assert await mct.redeem(db, token, u) is True
    assert (await reload(db, m)).user_id == u.id


async def test_not_in_org_redeem_leaves_token_usable(db, org, other_org):
    qaid = await mk_user(db, org.id, 1)
    outsider = await mk_user(db, other_org.id, 2)
    insider = await mk_user(db, org.id, 3)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, outsider) is False
        assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None
        assert await mct.redeem(db, token, insider) is True


async def test_minter_lost_scope_does_not_burn_token(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id, "majlis", "Austin")):
        assert await mct.redeem(db, token, a) is False
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None


async def test_epoch_mismatch_burns_with_own_reason(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    m.claim_epoch += 1
    await db.commit()
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is False
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is not None
    assert "epoch_mismatch" in (await audits(db, "claim_link_rejected"))[0].reason


async def test_redeem_unproven_selfhosted_signup_rejected(db, org):
    qaid = await mk_user(db, org.id, 1)
    u = await mk_user(db, org.id, 2)
    u.email_verified_at = ""  # self-hosted signup still waiting for its first inbox proof
    await db.commit()
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, u) is False


async def test_redeem_other_org_account_rejected(db, org, other_org):
    qaid = await mk_user(db, org.id, 1)
    outsider = await mk_user(db, other_org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, outsider) is False
    assert (await reload(db, m)).user_id is None


def _tamper(token, **changes):
    body, sig = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload.update(changes)
    new = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()
    return f"{new}.{sig}"


async def test_token_tamper_rejected(db, org):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m1 = await mk_member(db, org.id, 1)
    m2 = await mk_member(db, org.id, 2, majlis="Dallas")
    token, _ = await mct.mint_token(db, m1, qaid.id)
    bad = [
        _tamper(token, m=m2.id),                       # other member
        _tamper(token, x=9999999999),                  # extended expiry
        _tamper(token, e=5),                           # epoch
        token[:-3] + ("AAA" if not token.endswith("AAA") else "BBB"),  # signature
        token.split(".")[0],                           # no signature
        "garbage", "", "a.b.c", ".",
    ]
    with scope_returns(qaid_scope(org.id, qaid.id)):
        for t in bad:
            assert await mct.redeem(db, t, a) is False
    assert (await reload(db, m1)).user_id is None and (await reload(db, m2)).user_id is None
    # the real token was never consumed by tampered attempts
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.used_at is None
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True


async def test_redeem_without_secret_is_false(db, org, monkeypatch):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    monkeypatch.delenv("MKA_MEMBER_CLAIM_SECRET")
    assert await mct.redeem(db, token, a) is False


def test_rate_state_fails_closed_and_limits():
    with patch(RL_PATCH, side_effect=RuntimeError("redis down")):
        assert mct.rate_state(1, "8.8.8.8") == "unavailable"
    with patch(RL_PATCH, return_value=(False, 99, 60)):
        assert mct.rate_state(1, "8.8.8.8") == "limited"
    with patch(RL_PATCH, return_value=(True, 1, 60)):
        assert mct.rate_state(1, "8.8.8.8") == "ok"


def test_ip_limits_leave_room_for_sign_up_drives_behind_one_ip():
    from src.services.mka import member_claim

    assert (mct.USER_LIMIT_PER_DAY, mct.IP_LIMIT_PER_HOUR) == (10, 60)
    assert (member_claim.USER_LIMIT_PER_DAY, member_claim.IP_LIMIT_PER_HOUR) == (5, 200)


async def test_redeem_refuses_a_qaid_rejected_account_and_burns_the_link(db, org):
    from src.db.mka_member import MkaMemberClaim

    qaid = await mk_user(db, org.id, 1)
    banned = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    mid, bid, oid = m.id, banned.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=bid, source="signup_amc", status="rejected", reason="qaid said no"))
    await db.commit()
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(oid, qaid.id)):
        assert await mct.redeem(db, token, banned) is False
    assert (await db.get(MkaMember, mid, populate_existing=True)).user_id is None
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is not None  # terminal
    why = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "claim_link_rejected"))).scalars().one()
    assert why.reason.startswith("not_linked")
