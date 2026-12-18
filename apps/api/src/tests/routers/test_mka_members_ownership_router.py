"""MKA fork: the roster-email ownership email and its public confirm / reject endpoints (security wave E2, M2, M7)."""

import re
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberOwnershipToken, utcnow
from src.db.organization_config import OrganizationConfig
from src.db.users import AnonymousUser, APITokenUser, BackofficeAPITokenUser
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.mka import member_ownership as own
from src.services.mka import member_queue as queue
from src.services.mka.member_claim import claim_by_amc
from src.services.mka.member_link import link_member
from src.tests.services.mka.test_member_claim import fake_rate_limit, mk_member, mk_user, request  # noqa: F401

DELIVER = "src.services.mka.member_ownership.email_pipeline.deliver_message"
SYNC = "src.services.mka.member_link.sync_member_groups_after_save"
BASE = "/api/v1/mka/members/ownership"


@pytest.fixture(autouse=True)
async def _setup(db, org, monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    monkeypatch.delenv("MKA_AUTOMATION_TEST_RECIPIENT", raising=False)
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    with patch(SYNC, new=AsyncMock()), patch("src.services.mka.member_ownership.check_rate_limit", return_value=(True, 1, 60)):
        yield


def client(db, user=None):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user or AnonymousUser()
    app.dependency_overrides[get_authenticated_user] = lambda: user or AnonymousUser()
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user or AnonymousUser()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


class Mailbox:
    def __init__(self):
        self.sent: list[dict] = []

    def __call__(self, **message):
        self.sent.append(message)

    def tokens(self, which=-1) -> dict:
        body = self.sent[which]["body"]
        return {m.group(1): m.group(2) for m in re.finditer(r"action=(confirm|reject)&amp;token=([^\"&]+)", body)}


async def provisional_with_email(db, org, n=1, sf_email="parent@test.invalid"):
    """An account that claimed a member whose roster email differs: provisional link + one ownership email."""
    u = await mk_user(db, org, n, last="Khan", email=f"me{n}@test.invalid")
    m = await mk_member(db, org.id, n, f"10{n:02d}", last="Khan", email=sf_email)
    box = Mailbox()
    with patch("src.services.mka.member_claim._schedule_ownership_email") as scheduled:
        await claim_by_amc(db, request(), u, f"10{n:02d}", "profile_gate")
    scheduled.assert_called_once()
    with patch(DELIVER, side_effect=box):  # what the background task does, with the test session
        await own.send_ownership_email(db, request(), m.id, u.id)
    return u, await db.get(MkaMember, m.id, populate_existing=True), box


# --- the email ------------------------------------------------------------------------------------------------------


async def test_the_email_goes_to_the_roster_address_without_pii(db, org):
    u, m, box = await provisional_with_email(db, org)
    (msg,) = box.sent
    assert msg["to"] == "parent@test.invalid"
    assert msg["subject"] == "An Ilm account was linked to your MKA membership"
    html, text = msg["body"], msg["text"]
    assert "Hello F," in html and "An Ilm account was linked to your MKA membership." in html
    assert "Yes, this is me" in html
    assert "This wasn&#x27;t me" in html or "This wasn't me" in html
    for secret in ("1001", "me1@test.invalid", "parent@test.invalid", "Khan"):  # no AMC ID, account email or last name
        assert secret not in html and secret not in text, secret
    assert set(box.tokens()) == {"confirm", "reject"}
    assert "/mka/ownership?action=confirm&token=" in text


async def test_the_email_names_the_linked_account_by_masked_email_and_first_initial(db, org):
    """M1: the owner must be able to recognise WHICH account was linked, without the email giving it away."""
    u, _m, box = await provisional_with_email(db, org)
    (msg,) = box.sent
    for part in (msg["body"], msg["text"]):
        assert "m***@t***.invalid" in part  # masked account email: first char, first char of the domain label, the TLD
        assert "starting with U" in part  # the account's first-name initial (the roster member is "F")
        assert "me1@test.invalid" not in part and u.username not in part  # never the full email or the username
    assert "m***@t***.invalid" in msg["text"].split("Yes, this is me:")[0]  # shown BEFORE the confirm link


def test_account_hint_masks_the_email_and_gives_the_first_initial():
    class U:
        email, first_name = "Jane.Doe@Gmail.com", " jane"

    assert own.account_hint(U()) == ("J***@G***.com", "J")  # first characters as stored: only the tail is hidden

    class V:
        email, first_name = "x@y.org", ""

    assert own.account_hint(V()) == ("x***@y***.org", "")


async def test_at_most_one_email_per_member_per_24_hours(db, org):
    u, m, box = await provisional_with_email(db, org)
    with patch(DELIVER, side_effect=box):
        assert await own.send_ownership_email(db, request(), m.id, u.id) is False
    assert len(box.sent) == 1
    # the limit lapses after a day
    for t in (await db.execute(select(MkaMemberOwnershipToken))).scalars().all():
        t.issued_at = utcnow() - timedelta(hours=25)
    await db.commit()
    with patch(DELIVER, side_effect=box):
        assert await own.send_ownership_email(db, request(), m.id, u.id) is True
    assert len(box.sent) == 2


async def test_no_email_without_the_secret_or_when_the_send_fails(db, org, monkeypatch):
    monkeypatch.delenv("MKA_MEMBER_CLAIM_SECRET")
    u, m, box = await provisional_with_email(db, org)
    assert box.sent == []
    assert (await db.get(MkaMember, m.id, populate_existing=True)).link_status == "provisional"  # the link still stands
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "test-secret-not-real")
    with patch(DELIVER, side_effect=RuntimeError("smtp down")):
        assert await own.send_ownership_email(db, request(), m.id, u.id) is False
    assert (await db.execute(select(MkaMemberOwnershipToken))).scalars().all() == []  # a retry is not blocked


async def test_test_recipient_redirect_applies(db, org, monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", "qa@test.invalid")
    _u, m, box = await provisional_with_email(db, org)
    assert box.sent[0]["to"] == "qa@test.invalid" and box.sent[0]["subject"].startswith("[TEST -> p***@t***.invalid]")
    # the roster owner never got it: the notice stays required (the link cannot auto-confirm) and the audit says so
    assert (await db.get(MkaMember, m.id, populate_existing=True)).owner_notice == "required"
    actions = [a.action for a in (await db.execute(select(MkaMemberAudit))).scalars().all()]
    assert "ownership_email_test_delivery" in actions and "ownership_email_sent" not in actions


async def test_test_redirect_masks_the_address_and_carries_no_live_token(db, org, monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_TEST_RECIPIENT", "qa@test.invalid")
    _u, _m, box = await provisional_with_email(db, org, sf_email="parent@test.invalid")
    (msg,) = box.sent
    for part in (msg["subject"], msg["body"], msg["text"]):
        assert "parent@test.invalid" not in part and "parent" not in part
    assert "p***@t***.invalid" in msg["subject"] and "TEST REDIRECT" in msg["text"]
    assert "token=" not in msg["body"] and "token=" not in msg["text"] and box.tokens() == {}
    # every minted token is unrevealed: nothing in the mail can redeem one
    assert "action=confirm" not in msg["text"] and "action=reject" not in msg["text"]


def test_mask_address():
    assert own.mask_address("jane.doe@gmail.com") == "j***@g***.com"
    assert own.mask_address("garbage") == "***" and own.mask_address("") == "***"


async def test_non_redirected_mail_keeps_live_links_and_subject(db, org):
    _u, _m, box = await provisional_with_email(db, org)
    (msg,) = box.sent
    assert msg["subject"] == "An Ilm account was linked to your MKA membership" and "TEST" not in msg["text"]
    assert set(box.tokens()) == {"confirm", "reject"}


# --- confirm / reject -----------------------------------------------------------------------------------------------


async def test_get_never_changes_anything(db, org):
    u, m, box = await provisional_with_email(db, org)
    token = box.tokens()["confirm"]
    async with client(db) as c:
        r = await c.post(f"{BASE}/confirm/check", json={"token": token})
        assert r.status_code == 200 and r.json() == {
            "status": "ready", "action": "confirm", "account": {"email": "m***@t***.invalid", "initial": "U"},
        }
        assert "me1@test.invalid" not in r.text  # the page shows the masked account only
        assert (await c.post(f"{BASE}/reject/check", json={"token": token})).status_code == 400  # wrong action for the token
        assert (await c.get(f"{BASE}/confirm", params={"token": token})).status_code == 405  # no token in a GET query string
    m = await db.get(MkaMember, m.id, populate_existing=True)
    assert (m.user_id, m.link_status) == (u.id, "provisional")
    assert all(t.used_at is None for t in (await db.execute(select(MkaMemberOwnershipToken))).scalars().all())


async def test_confirm_makes_the_link_confirmed_and_approves_the_claim(db, org):
    u, m, box = await provisional_with_email(db, org)
    token, mid, uid = box.tokens()["confirm"], m.id, u.id
    async with client(db) as c:
        r = await c.post(f"{BASE}/confirm", json={"token": token})
        assert r.status_code == 200 and r.json() == {"status": "confirmed"}
        replay = await c.post(f"{BASE}/confirm", json={"token": token})
        assert replay.status_code == 400  # single use
        assert (await c.post(f"{BASE}/reject", json={"token": box.tokens()["reject"]})).status_code == 400  # the pair is burned
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status, m.provisional_until) == (uid, "confirmed", None)
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid))).scalars().one()
    assert (claim.status, claim.reason) == ("approved", "email_confirmed")
    actions = [a.action for a in (await db.execute(select(MkaMemberAudit))).scalars().all()]
    assert "ownership_confirmed" in actions


async def _confirm_is_recorded_only(db, org, setup):
    """An owner's "Yes" on a CONTESTED claim only records the answer: nothing confirms, nothing closes (M1)."""
    u, m, box = await provisional_with_email(db, org)
    mid, uid = m.id, u.id
    await setup(u, m)
    async with client(db) as c:
        r = await c.post(f"{BASE}/confirm", json={"token": box.tokens()["confirm"]})
        assert r.status_code == 200 and r.json() == {"status": "recorded"}
        assert (await c.post(f"{BASE}/confirm", json={"token": box.tokens()["confirm"]})).status_code == 400  # single use
        # "This wasn't me" is still available: the answer "yes" did not burn it
        assert (await c.post(f"{BASE}/reject/check", json={"token": box.tokens()["reject"]})).status_code == 200
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (uid, "provisional")  # not confirmed
    pending = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid, MkaMemberClaim.status == "pending"))).scalars().all()
    assert len(pending) >= 2 or any(c.reason in ("contested_provisional", "last_name_mismatch") for c in pending)
    actions = [a.action for a in (await db.execute(select(MkaMemberAudit))).scalars().all()]
    assert "ownership_confirm_recorded" in actions
    assert "ownership_confirmed" not in actions and "claim_superseded" not in actions and "dispute_closed_by_owner" not in actions
    return mid


async def test_a_contested_confirm_with_a_rival_claim_does_not_confirm_or_close_the_dispute(db, org):
    async def setup(u, m):
        rival = await mk_user(db, org, 9, last="Khan")
        await claim_by_amc(db, request(), rival, "1001", "profile_gate")  # a proven rival: contested_provisional
        assert (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.reason == "contested_provisional"))).scalars().one()

    mid = await _confirm_is_recorded_only(db, org, setup)
    rival_claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.reason == "contested_provisional"))).scalars().one()
    assert rival_claim.status == "pending"  # still in the Qaid queue
    assert mid


async def test_a_contested_confirm_with_a_mismatch_hold_does_not_confirm(db, org):
    async def setup(u, m):
        other = await mk_user(db, org, 8, last="Zzz", email="other@test.invalid", verified=True)
        db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=other.id, source="profile_gate", status="pending",
                              reason="last_name_mismatch"))  # an earlier hold that predates the provisional link
        await db.commit()

    await _confirm_is_recorded_only(db, org, setup)


async def test_an_unproven_rival_claim_does_not_stop_the_owner_confirming(db, org):
    """Round 3, m4: any org account can type an AMC ID. A rival whose inbox is NOT proven (``email_unverified``) must not
    turn the roster owner's "yes" into "recorded", consistent with ``link_member``'s contest rule."""
    u, m, box = await provisional_with_email(db, org)
    mid, uid = m.id, u.id
    rival = await mk_user(db, org, 6, last="Zzz", email="rival@test.invalid", verified=False)
    db.add(MkaMemberClaim(org_id=org.id, member_id=mid, user_id=rival.id, source="profile_gate", status="pending", reason="email_unverified"))
    await db.commit()
    async with client(db) as c:
        r = await c.post(f"{BASE}/confirm", json={"token": box.tokens()["confirm"]})
    assert r.status_code == 200 and r.json() == {"status": "confirmed"}
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (uid, "confirmed")


async def test_a_confirm_with_an_open_dispute_row_does_not_confirm(db, org):
    async def setup(u, m):
        other = await mk_user(db, org, 7, last="Khan")
        db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=other.id, source="profile_gate", status="pending",
                              reason="contested_provisional"))
        await db.commit()

    await _confirm_is_recorded_only(db, org, setup)


async def test_an_uncontested_confirm_still_confirms(db, org):
    u, m, box = await provisional_with_email(db, org)
    async with client(db) as c:
        assert (await c.post(f"{BASE}/confirm", json={"token": box.tokens()["confirm"]})).json() == {"status": "confirmed"}
    assert (await db.get(MkaMember, m.id, populate_existing=True)).link_status == "confirmed"


async def test_reject_unlinks_blocks_and_flags(db, org):
    u, m, box = await provisional_with_email(db, org)
    mid, uid, org_id = m.id, u.id, org.id
    async with client(db) as c:
        r = await c.post(f"{BASE}/reject", json={"token": box.tokens()["reject"]})
        assert r.status_code == 200 and r.json() == {"status": "rejected"}
        assert (await c.post(f"{BASE}/confirm", json={"token": box.tokens()["confirm"]})).status_code == 400
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (None, None) and m.claim_epoch == 1
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid))).scalars().one()
    assert (claim.user_id, claim.status, claim.reason) == (uid, "rejected", "owner_rejected")
    # the account cannot claim it again; an admin can still link it
    from src.db.users import User

    await claim_by_amc(db, request(), await db.get(User, uid), "1001", "profile_gate")
    assert (await db.get(MkaMember, mid, populate_existing=True)).user_id is None
    # the majlis Qaid sees it in the digest as flagged
    assert [x.id for x in await queue.flagged_members(db, org_id)] == [mid]
    assert await link_member(db, mid, uid, "admin", 99)
    assert await queue.flagged_members(db, org_id) == []


async def test_a_token_for_an_old_epoch_is_dead(db, org):
    u, m, box = await provisional_with_email(db, org)
    old = box.tokens()["confirm"]
    mid = m.id
    m.claim_epoch = 5  # e.g. an unlink and relink since
    db.add(m)
    await db.commit()
    async with client(db) as c:
        assert (await c.post(f"{BASE}/confirm", json={"token": old})).status_code == 400
        assert (await c.post(f"{BASE}/confirm/check", json={"token": old})).status_code == 400
    assert (await db.get(MkaMember, mid, populate_existing=True)).link_status == "provisional"


async def test_a_token_for_a_member_now_held_by_someone_else_is_dead(db, org):
    u, m, box = await provisional_with_email(db, org)
    token, mid = box.tokens()["confirm"], m.id
    from src.services.mka.member_link import unlink_member

    await unlink_member(db, mid, None)  # epoch bumps: dead token
    async with client(db) as c:
        assert (await c.post(f"{BASE}/confirm", json={"token": token})).status_code == 400


async def test_expired_tampered_and_garbage_tokens_are_invalid(db, org):
    u, m, box = await provisional_with_email(db, org)
    token = box.tokens()["confirm"]
    async with client(db) as c:
        assert (await c.post(f"{BASE}/confirm", json={"token": token + "x"})).status_code == 400
        assert (await c.post(f"{BASE}/confirm", json={"token": "nonsense"})).status_code == 400
        assert (await c.post(f"{BASE}/confirm", json={})).status_code == 400
        assert (await c.post(f"{BASE}/bogus", json={"token": token})).status_code == 404
        for t in (await db.execute(select(MkaMemberOwnershipToken))).scalars().all():
            t.expires_at = utcnow() - timedelta(minutes=1)
        await db.commit()
        assert (await c.post(f"{BASE}/confirm", json={"token": token})).status_code == 400


async def test_api_token_callers_get_403(db, org):
    u, m, box = await provisional_with_email(db, org)
    token = box.tokens()["confirm"]
    for caller in (APITokenUser(id=1, org_id=org.id), BackofficeAPITokenUser(id=1)):
        async with client(db, caller) as c:
            assert (await c.post(f"{BASE}/confirm", json={"token": token})).status_code == 403
            assert (await c.post(f"{BASE}/confirm/check", json={"token": token})).status_code == 403
            assert (await c.post("/api/v1/mka/members/claim/redeem", json={"token": "x"})).status_code == 403
    assert (await db.get(MkaMember, m.id, populate_existing=True)).link_status == "provisional"


async def test_confirm_needs_the_account_in_the_members_org(db, org):
    from src.db.user_organizations import UserOrganization

    u, m, box = await provisional_with_email(db, org)
    token, mid = box.tokens()["confirm"], m.id
    await db.delete((await db.execute(select(UserOrganization).where(UserOrganization.user_id == u.id))).scalars().one())
    await db.commit()
    async with client(db) as c:
        assert (await c.post(f"{BASE}/confirm", json={"token": token})).status_code == 400
    assert (await db.get(MkaMember, mid, populate_existing=True)).link_status == "provisional"


async def test_this_wasnt_me_still_works_after_a_qaid_confirm(db, org):
    u, m, box = await provisional_with_email(db, org)
    mid, uid, oid = m.id, u.id, org.id
    pending = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid, MkaMemberClaim.reason == "provisional_link"))).scalars().one()
    assert await queue.confirm_provisional(db, claim_id=pending.id, member_id=mid, org_id=oid, claimant=uid, actor=99)  # the owner's tokens are untouched
    assert (await db.get(MkaMember, mid, populate_existing=True)).link_status == "confirmed"
    async with client(db) as c:
        assert (await c.post(f"{BASE}/reject/check", json={"token": box.tokens()["reject"]})).status_code == 200
        assert (await c.post(f"{BASE}/confirm/check", json={"token": box.tokens()["confirm"]})).status_code == 400  # nothing left to confirm
        assert (await c.post(f"{BASE}/reject", json={"token": box.tokens()["reject"]})).status_code == 200
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (None, None)  # a confirmed (b) link is unlinked by the owner's reject
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid, MkaMemberClaim.user_id == uid))).scalars().one()
    assert claim.status == "rejected" and claim.reason == "owner_rejected"
    assert oid == org.id


@pytest.mark.parametrize("action", ["confirm", "reject"])
async def test_a_token_that_expires_while_waiting_for_the_member_lock_is_refused(db, org, action):
    """``redeem`` judges the token before the member lock; it must judge it again under the lock."""
    u, m, box = await provisional_with_email(db, org)
    uid, mid = u.id, m.id
    token = box.tokens()[action]
    original = own._live_row
    calls = []

    async def expiring_after_the_first_look(session, tok, act):
        result = await original(session, tok, act)
        calls.append(1)
        if len(calls) == 1:  # valid at the first look...
            for t in (await session.execute(select(MkaMemberOwnershipToken))).scalars().all():
                t.expires_at = utcnow() - timedelta(minutes=1)  # ...and expired before the lock is granted
            await session.commit()
        return result

    with patch.object(own, "_live_row", expiring_after_the_first_look):
        assert await own.redeem(db, token, action) is None
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (uid, "provisional")
    assert all(t.used_at is None for t in (await db.execute(select(MkaMemberOwnershipToken))).scalars().all())


async def test_a_case_b_link_only_auto_confirms_after_the_owner_tokens_expire(db, org):
    u, m, box = await provisional_with_email(db, org)
    mid = m.id
    m = await db.get(MkaMember, mid, populate_existing=True)
    # the link and the owner's tokens both last 30 days: the clock may not harden it earlier
    assert m.provisional_until is not None
    live = (await db.execute(select(MkaMemberOwnershipToken))).scalars().all()
    assert live and all(m.provisional_until >= t.expires_at for t in live)
    m.provisional_until = utcnow() - timedelta(days=1)  # an earlier stamp (e.g. an older link): still waits for the tokens
    db.add(m)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, org.id) == 0
    for t in live:
        t.expires_at = utcnow() - timedelta(minutes=1)
        db.add(t)
    await db.commit()
    assert await queue.confirm_stale_provisional(db, org.id) == 1
    # and after the auto-confirm the (expired) reject link is dead
    async with client(db) as c:
        assert (await c.post(f"{BASE}/reject", json={"token": box.tokens()["reject"]})).status_code == 400


# --- CodeRabbit review of PR 82: confirmation and roster values commit together --------------------------------------


WRITE = "src.services.mka.member_link._write_profile"


async def test_an_owner_confirm_whose_roster_write_fails_confirms_nothing_and_keeps_the_token(db, org):
    """The link must never end up confirmed without its roster values: both commit together or neither does."""
    u, m, box = await provisional_with_email(db, org)
    mid, uid = m.id, u.id
    token = box.tokens()["confirm"]
    with patch(WRITE, side_effect=RuntimeError("profile write failed")), pytest.raises(RuntimeError):
        await own.redeem(db, token, "confirm")
    await db.rollback()
    m = await db.get(MkaMember, mid, populate_existing=True)
    assert (m.user_id, m.link_status) == (uid, "provisional")
    assert (await own.redeem(db, token, "confirm")) == "confirmed"  # the same email link still works afterwards


async def test_a_qaid_confirm_whose_roster_write_fails_confirms_nothing(db, org):
    u, m, _box = await provisional_with_email(db, org)
    mid, uid, oid = m.id, u.id, org.id
    claim = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == mid))).scalars().one()
    cid = claim.id
    with patch(WRITE, side_effect=RuntimeError("profile write failed")), pytest.raises(RuntimeError):
        await queue.confirm_provisional(db, claim_id=cid, member_id=mid, org_id=oid, claimant=uid, actor=99)
    await db.rollback()
    assert (await db.get(MkaMember, mid, populate_existing=True)).link_status == "provisional"
    assert (await db.get(MkaMemberClaim, cid, populate_existing=True)).status == "pending"


async def test_a_confirm_writes_the_roster_values_in_the_same_commit(db, org):
    from src.db.mka_user_profile import MkaUserProfile

    u, m, box = await provisional_with_email(db, org)
    uid = u.id
    assert (await own.redeem(db, box.tokens()["confirm"], "confirm")) == "confirmed"
    profile = (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == uid))).scalars().one()
    assert (profile.majlis, profile.amc_id) == ("Dallas", "1001")


async def test_an_owner_confirm_succeeds_when_the_roster_majlis_is_no_longer_mapped(db, org):
    """R2-I1: a renamed/merged majlis must not make the owner's "yes" a 500."""
    u, m, box = await provisional_with_email(db, org)
    mid, uid = m.id, u.id
    m.majlis = "Atlantis"
    await db.commit()
    assert (await own.redeem(db, box.tokens()["confirm"], "confirm")) == "confirmed"
    assert (await db.get(MkaMember, mid, populate_existing=True)).link_status == "confirmed"
    audited = (await db.execute(select(MkaMemberAudit).where(MkaMemberAudit.action == "confirm_unknown_majlis"))).scalars().all()
    assert [a.user_id for a in audited] == [uid]
