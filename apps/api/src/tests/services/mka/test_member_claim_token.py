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


async def mk_user(db, org_id, n, *, verified=True, role_id=4, last="L", email=None):
    """``last`` defaults to the roster row's last name (``mk_member``), because redeem needs the names to match (M3)."""
    u = User(
        username=f"ct{n}", first_name="U", last_name=last, email=email or f"ct{n}@test.invalid", password="x",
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


async def mk_member(db, org_id, n=1, majlis="Dallas", region="Gulf", *, last="L", email=None):
    m = MkaMember(
        org_id=org_id, sf_contact_id=f"003{n:015d}", first_name="F", last_name=last, sf_email=email,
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


# --- M3: hardening ---------------------------------------------------------------------------------------------------

SCHEDULE = "src.services.mka.member_claim._schedule_ownership_email"
SYNC = "src.services.mka.member_link.sync_member_groups_after_save"


@pytest.fixture
def mail():
    """No group sync, and the ownership email is only SCHEDULED (the mock records who it would go to)."""
    with patch(SYNC), patch(SCHEDULE) as scheduled:
        yield scheduled


async def test_redeem_needs_the_same_last_name_and_does_not_burn_the_token(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    wrong = await mk_user(db, org.id, 2, last="Someone Else")
    right = await mk_user(db, org.id, 3, last="  l ")  # normalised: case, whitespace
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, wrong) is False
        assert (await reload(db, m)).user_id is None
        row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
        assert row.used_at is None  # a wrong account must not burn the link for the rightful recipient
        assert [a.reason.split(" ")[0] for a in await audits(db, "claim_link_rejected")] == ["last_name_mismatch"]
        assert await mct.redeem(db, token, right) is True
    assert (await reload(db, m)).user_id == right.id


async def test_redeem_with_a_partial_last_name_is_refused(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    partial = await mk_user(db, org.id, 2, last="Khan")
    m = await mk_member(db, org.id, last="Ali Khan")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, partial) is False
    assert (await reload(db, m)).user_id is None


async def test_redeem_with_a_different_roster_email_is_provisional_and_sends_the_ownership_email(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2, email="me@test.invalid")
    m = await mk_member(db, org.id, email="parent@test.invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
    m = await reload(db, m)
    assert (m.user_id, m.link_status, m.claim_method, m.owner_notice) == (a.id, "provisional", "claim_link", "required")
    assert m.provisional_until is not None
    mail.assert_called_once()
    assert mail.call_args.args[2:] == (m.id, a.id)  # (db, request, member_id, user_id)
    from src.db.mka_member import MkaMemberClaim

    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == m.id))).scalars().one()
    assert (claim.user_id, claim.status, claim.reason) == (a.id, "pending", "provisional_link")  # the Qaid's confirm item


async def test_redeem_by_the_roster_email_owner_is_confirmed_without_an_email(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2, email=" Parent@Test.Invalid")
    m = await mk_member(db, org.id, email="parent@test.invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
    m = await reload(db, m)
    assert (m.user_id, m.link_status, m.claim_method) == (a.id, "confirmed", "claim_link")
    mail.assert_not_called()


async def test_redeem_with_no_roster_email_is_provisional_for_the_qaid(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id, email=None)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
    m = await reload(db, m)
    assert (m.link_status, m.owner_notice) == ("provisional", None)  # nobody to tell: the Qaid confirms (never the clock)
    mail.assert_not_called()


async def test_a_claim_link_lives_seven_days(db, org):
    qaid = await mk_user(db, org.id, 1)
    m = await mk_member(db, org.id)
    token, expires_at = await mct.mint_token(db, m, qaid.id)
    assert mct.TOKEN_TTL == timedelta(days=7)
    assert timedelta(days=6, hours=23) < expires_at - utcnow() <= timedelta(days=7)
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.expires_at - row.issued_at == timedelta(days=7)
    assert token


async def test_minting_a_new_link_invalidates_the_earlier_unredeemed_ones(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    other = await mk_member(db, org.id, 2)
    old, _ = await mct.mint_token(db, m, qaid.id)
    untouched, _ = await mct.mint_token(db, other, qaid.id)  # another member's link is not affected
    new, _ = await mct.mint_token(db, m, qaid.id)
    assert [x.reason for x in await audits(db, "claim_link_revoked")] == ["superseded by a new link (1)"]
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, old, a) is False
        assert (await reload(db, m)).user_id is None
        assert await mct.redeem(db, new, a) is True
    other_user = await mk_user(db, org.id, 3)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, untouched, other_user) is True


async def test_revoke_invalidates_every_unredeemed_link_and_is_audited(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2)
    m = await mk_member(db, org.id)
    t1, _ = await mct.mint_token(db, m, qaid.id)
    assert await mct.revoke_tokens(db, m, qaid.id) == 1
    assert await mct.revoke_tokens(db, m, qaid.id) == 0  # nothing left
    audited = await audits(db, "claim_link_revoked")
    assert [x.actor_user_id for x in audited][-1] == qaid.id and "revoked by" in audited[-1].reason
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, t1, a) is False
    assert (await reload(db, m)).user_id is None


async def test_the_minter_cannot_redeem_their_own_link(db, org, mail):
    qaid = await mk_user(db, org.id, 1)  # same last name as the roster row: only the minter rule stops them
    m = await mk_member(db, org.id)
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, qaid) is False
    assert (await reload(db, m)).user_id is None
    assert [a.reason.split(" ")[0] for a in await audits(db, "claim_link_rejected")] == ["minter_cannot_redeem"]
    row = (await db.execute(select(MkaMemberClaimToken))).scalars().one()
    assert row.used_at is None  # the link still works for the real recipient


async def test_a_shared_roster_email_never_confirms_a_claim_link(db, org, mail):
    """M3 parity with self-claim rule (a): a family inbox shared by several active members proves nothing about WHICH."""
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2, email="family@test.invalid")
    m = await mk_member(db, org.id, 1, email="family@test.invalid")
    await mk_member(db, org.id, 2, email=" Family@Test.Invalid")  # a second active member on the same address
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is True
    m = await reload(db, m)
    # the roster address IS the redeemer's own: an ownership email would land in their inbox and let them confirm
    # themselves (round 3, I1). No email, no notice: only the Qaid can confirm.
    assert (m.link_status, m.owner_notice) == ("provisional", None)
    mail.assert_not_called()


async def test_a_sibling_on_a_shared_inbox_is_never_auto_confirmed(db, org, mail):
    from src.services.mka import member_queue as queue

    qaid = await mk_user(db, org.id, 1)
    sibling = await mk_user(db, org.id, 2, email="family@test.invalid")
    m = await mk_member(db, org.id, 1, email="family@test.invalid")
    await mk_member(db, org.id, 2, email="family@test.invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, sibling) is True
    mail.assert_not_called()
    m = await reload(db, m)
    m.provisional_until = utcnow() - timedelta(days=1)  # 30 days later
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, org.id) == 0
    assert (await reload(db, m)).link_status == "provisional"  # the Qaid decides


async def test_an_unproven_inbox_never_redeems_even_with_the_roster_email(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    a = await mk_user(db, org.id, 2, email="parent@test.invalid", verified=False)
    m = await mk_member(db, org.id, email="parent@test.invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, a) is False
    assert (await reload(db, m)).user_id is None


# --- CodeRabbit review of PR 82 ---------------------------------------------------------------------------------------


async def test_a_shared_roster_inbox_gets_no_ownership_email_even_for_a_different_account_email(db, org, mail):
    """A family inbox proves nothing about WHICH member: whoever holds it must not be able to confirm (or auto-confirm)
    a link, whatever address the redeeming account itself has."""
    qaid = await mk_user(db, org.id, 1)
    redeemer = await mk_user(db, org.id, 2, email="personal@test.invalid")
    m = await mk_member(db, org.id, 1, email="family@test.invalid")
    await mk_member(db, org.id, 2, email=" Family@Test.Invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, redeemer) is True
    m = await reload(db, m)
    assert (m.link_status, m.owner_notice) == ("provisional", None)
    mail.assert_not_called()


async def test_an_unshared_roster_inbox_still_gets_the_ownership_email(db, org, mail):
    qaid = await mk_user(db, org.id, 1)
    redeemer = await mk_user(db, org.id, 2, email="personal@test.invalid")
    m = await mk_member(db, org.id, 1, email="owner@test.invalid")
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(org.id, qaid.id)):
        assert await mct.redeem(db, token, redeemer) is True
    assert (await reload(db, m)).owner_notice == "required"
    mail.assert_called_once()


async def test_a_refused_provisional_link_does_not_use_up_the_token(db, org, mail):
    """``_add_pending`` refuses an account whose earlier claim was rejected by the OWNER ("not me"); the rejection is
    recoverable-by-design (the Qaid can still link), so the jti must NOT stay consumed."""
    from src.db.mka_member import MkaMemberClaim

    qaid = await mk_user(db, org.id, 1)
    redeemer = await mk_user(db, org.id, 2, email="personal@test.invalid")
    m = await mk_member(db, org.id, 1, email="owner@test.invalid")
    mid, rid, oid = m.id, redeemer.id, org.id
    db.add(MkaMemberClaim(org_id=oid, member_id=mid, user_id=rid, source="profile_gate", status="rejected", reason="owner_rejected"))
    await db.commit()
    token, _ = await mct.mint_token(db, m, qaid.id)
    with scope_returns(qaid_scope(oid, qaid.id)):
        assert await mct.redeem(db, token, redeemer) is False
    assert (await db.get(MkaMember, mid, populate_existing=True)).user_id is None
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is None
    assert len(await audits(db, "claim_link_rejected")) == 1


async def test_minting_locks_the_member_row_before_revoking_open_links(db, org, mail):
    """CodeRabbit (PR 82): two concurrent mints for one member must serialize, or both commit a live link and the
    older one is never revoked."""
    from src.tests.lock_spy import watch_row_locks

    qaid = await mk_user(db, org.id, 1)
    m = await mk_member(db, org.id)
    log = watch_row_locks(db)
    real = mct._revoke_open

    async def spy(session, member_id, now):
        log.append("revoke_open")
        return await real(session, member_id, now)

    with patch.object(mct, "_revoke_open", spy):
        await mct.mint_token(db, m, qaid.id)
    locks = [i for i, e in enumerate(log) if e != "revoke_open" and "mka_member" in e[1]]
    assert locks and min(locks) < log.index("revoke_open")
