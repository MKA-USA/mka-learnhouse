"""Claim links: HMAC tokens, single use, epoch-bound, org-bound, minter-bound.

The redeem endpoint always answers ``{"status": "submitted"}``, so every assertion here is on what the database
did — the HTTP answer is asserted separately, once, for the whole family of failures. The two properties that
matter most are the ones an attacker can push on: a token must die on use, on an epoch bump, on tampering and on
expiry; and a *recoverable* refusal (wrong org, unproven mailbox, minter lost scope) must NOT burn it, or a
recipient who verifies their mailbox a minute later finds a dead link.
"""

import base64
import json
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy import update as sa_update

from src.db.mka_member import MkaMember, MkaMemberClaimToken, utcnow
from src.db.mka_user_attributes import MkaUserAttributes
from src.services.mka import member_claim_token as claim_token
from src.tests.security_mka.conftest import (
    audits, claim_token_of, members, mk_user, reload, state_snapshot, token_rows,
)

REDEEM = "/claim/redeem"
NEUTRAL = {"status": "submitted"}


async def mint(db, world, key="dallas", *, by="qaid_dallas"):
    r = await members(db, world.uid(by), "post", f"/{world.mid(key)}/claim-link")
    assert r.status_code == 200, r.text
    return claim_token_of(r.json()["url"])


async def redeem(db, uid, token):
    return await members(db, uid, "post", REDEEM, json={"token": token})


async def linked_to(db, world, key="dallas"):
    return (await reload(db, world.row(key))).user_id


def tamper(token: str, **changes) -> str:
    """Re-sign nothing: rewrite the payload and keep the old signature (what a attacker without the secret can do)."""
    body, sig = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload.update(changes)
    return f"{base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode()).rstrip(b'=').decode()}.{sig}"


# ---------------------------------------------------------------------------
# single use
# ---------------------------------------------------------------------------

async def test_a_used_link_never_links_a_second_account(db, world):
    """Replay, isolated from the epoch: the row is freed WITHOUT bumping ``claim_epoch``, so the only thing that
    can stop the second redeem is the single-use flag."""
    token = await mint(db, world)
    first, second = await mk_user(db, world.org.id, 500, last="Zebraquill"), await mk_user(db, world.org.id, 501, last="Zebraquill")
    r1 = await redeem(db, first.id, token)
    assert r1.status_code == 200 and r1.json() == NEUTRAL
    assert await linked_to(db, world) == first.id

    await db.execute(sa_update(MkaMember).where(MkaMember.id == world.mid("dallas")).values(
        user_id=None, link_status=None, claim_method=None, claimed_at=None))
    await db.commit()
    epoch = (await reload(db, world.row("dallas"))).claim_epoch

    r2 = await redeem(db, second.id, token)
    assert r2.status_code == 200 and r2.text == r1.text  # indistinguishable
    assert await linked_to(db, world) is None, "a replayed claim link bound the row to a second account"
    row = (await token_rows(db))[0]
    assert row.used_by == first.id and row.used_at is not None
    assert (await reload(db, world.row("dallas"))).claim_epoch == epoch
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["unknown_or_used"]


async def test_an_unlink_bumps_the_epoch_and_kills_every_outstanding_link(db, world):
    token = await mint(db, world)
    admin_target = await mk_user(db, world.org.id, 502, last="Zebraquill")
    late = await mk_user(db, world.org.id, 503, last="Zebraquill")
    assert (await members(db, world.admin.id, "post", f"/{world.mid('dallas')}/link",
                          json={"user_id": admin_target.id})).status_code == 200
    assert (await members(db, world.admin.id, "post", f"/{world.mid('dallas')}/unlink")).status_code == 200
    assert (await reload(db, world.row("dallas"))).claim_epoch == 1

    r = await redeem(db, late.id, token)
    assert r.status_code == 200 and r.json() == NEUTRAL
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is not None  # terminal: the jti is consumed
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["epoch_mismatch"]


# ---------------------------------------------------------------------------
# forgery
# ---------------------------------------------------------------------------

async def test_a_tampered_link_never_redeems_and_never_burns_the_real_one(db, world):
    token = await mint(db, world)
    caller = await mk_user(db, world.org.id, 510, last="Zebraquill")
    other_member = world.mid("austin")
    payload = json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))
    forgeries = [
        tamper(token, m=other_member),                    # re-point at another roster row
        tamper(token, x=payload["x"] + 10 ** 9),          # extend the expiry
        tamper(token, e=payload["e"] + 1),                # survive an epoch bump
        tamper(token, j="0" * 22),                        # somebody else's jti
        token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB"),  # signature
        token.split(".")[0],                              # signature stripped
        token + ".", "." + token, ".", "", "garbage", "a.b.c",
        token.replace(".", "", 1),
    ]
    for forgery in forgeries:
        r = await redeem(db, caller.id, forgery)
        assert r.status_code == 200 and r.json() == NEUTRAL, forgery
    assert await linked_to(db, world) is None
    assert await linked_to(db, world, "austin") is None
    assert (await token_rows(db))[0].used_at is None  # the genuine jti was never consumed by a forgery
    assert await audits(db, "claim_link_rejected") == []  # an invalid signature is refused before any lookup
    # the genuine jti survived every forgery. A FRESH account redeems it: ``caller`` has spent its whole
    # 10/day redeem budget on the forgeries above, which is itself the point of that limit.
    recipient = await mk_user(db, world.org.id, 512, last="Zebraquill")
    assert (await redeem(db, recipient.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) == recipient.id


async def test_a_link_from_a_different_signing_secret_never_redeems(db, world, monkeypatch):
    token = await mint(db, world)  # signed with the suite's MKA_MEMBER_CLAIM_SECRET
    caller = await mk_user(db, world.org.id, 511, last="Zebraquill")
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "a-completely-different-secret")
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is None  # refused on signature, before the row was touched
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "sec-suite-secret-not-real")
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) == caller.id  # the refusal really was the signature


async def test_a_link_cannot_be_minted_without_a_secret(db, world, monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "")
    r = await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/claim-link")
    assert r.status_code == 503
    assert "token=" not in r.text and await token_rows(db) == []


# ---------------------------------------------------------------------------
# expiry
# ---------------------------------------------------------------------------

async def test_a_link_whose_signed_expiry_passed_is_refused_before_any_lookup(db, world, monkeypatch):
    """The signed ``exp`` is checked before the database is touched: an expired link writes nothing at all."""
    monkeypatch.setattr(claim_token, "TOKEN_TTL", timedelta(days=-14))  # every link is born expired
    r = await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/claim-link")
    assert r.status_code == 200, r.text
    token = claim_token_of(r.json()["url"])
    caller = await mk_user(db, world.org.id, 520, last="Zebraquill")
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None
    # minting wrote its own row and audit; the REDEEM added nothing at all (no rejection audit, no burn)
    assert len(await audits(db, "claim_link_minted")) == 1
    assert await audits(db, "claim_link_rejected") == []
    assert (await token_rows(db))[0].used_at is None


async def test_a_link_whose_row_expired_is_refused_and_burned(db, world):
    """The row's own ``expires_at`` is a terminal refusal: the jti is consumed so it cannot be retried."""
    token = await mint(db, world)
    row = (await token_rows(db))[0]
    row.expires_at = utcnow() - timedelta(seconds=1)  # the signed exp is still valid: only the row aged out
    await db.commit()
    caller = await mk_user(db, world.org.id, 521, last="Zebraquill")
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None
    assert (await db.execute(select(MkaMemberClaimToken))).scalars().one().used_at is not None
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["expired"]


# ---------------------------------------------------------------------------
# binding: org, minter, mailbox
# ---------------------------------------------------------------------------

async def test_a_link_for_another_orgs_member_refuses_this_orgs_account_and_survives(db, world):
    token = await mint(db, world, "org2_dallas", by="org2_qaid_dallas")
    outsider = await mk_user(db, world.org.id, 530, last="Crossvault")      # org 1
    insider = await mk_user(db, world.other_org.id, 531, last="Crossvault")  # org 2
    assert (await redeem(db, outsider.id, token)).json() == NEUTRAL
    assert await linked_to(db, world, "org2_dallas") is None
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is None  # recoverable: the recipient may still join the org
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["not_in_org"]
    assert (await redeem(db, insider.id, token)).json() == NEUTRAL
    assert await linked_to(db, world, "org2_dallas") == insider.id


async def test_a_minter_who_lost_scope_stops_the_link_but_does_not_burn_it(db, world):
    token = await mint(db, world)
    caller = await mk_user(db, world.org.id, 540, last="Zebraquill")
    row = await db.get(MkaUserAttributes, world.uid("qaid_dallas"))
    assert row is not None  # the Qaid's authority really does come from an attribute row
    row.stale = True  # the identity refresh could no longer prove the Qaid's address
    await db.commit()
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is None
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["minter_lost_scope"]
    row.stale = False
    await db.commit()
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) == caller.id


async def test_an_unproven_mailbox_stops_the_link_but_does_not_burn_it(db, world):
    token = await mint(db, world)
    caller = await mk_user(db, world.org.id, 550, verified=False, last="Zebraquill")
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is None
    assert [a.reason.split()[0] for a in await audits(db, "claim_link_rejected")] == ["email_not_verified"]
    caller.email_verified = True
    caller.email_verified_at = str(datetime.now())
    await db.commit()
    assert (await redeem(db, caller.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) == caller.id


# ---------------------------------------------------------------------------
# minting gate and rate limits
# ---------------------------------------------------------------------------

async def test_a_linked_or_inactive_row_cannot_be_minted(db, world):
    holder = await mk_user(db, world.org.id, 560, last="Zebraquill")
    await state_snapshot(db)
    assert (await members(db, world.admin.id, "post", f"/{world.mid('dallas')}/link",
                          json={"user_id": holder.id})).status_code == 200
    assert (await members(db, world.uid("qaid_dallas"), "post",
                          f"/{world.mid('dallas')}/claim-link")).status_code == 409
    assert (await members(db, world.uid("qaid_dallas"), "post",
                          f"/{world.mid('dallas_inactive')}/claim-link")).status_code == 409
    assert await token_rows(db) == []
    assert len(await audits(db, "claim_link_minted")) == 0


async def test_redeem_is_rate_limited_per_account_and_fails_closed(db, world):
    token = await mint(db, world)
    attacker, victim = await mk_user(db, world.org.id, 570, last="Zebraquill"), await mk_user(db, world.org.id, 571, last="Zebraquill")
    for _ in range(claim_token.USER_LIMIT_PER_DAY):  # burn the account's daily budget on garbage
        assert (await redeem(db, attacker.id, "junk.token.here")).json() == NEUTRAL
    assert (await redeem(db, attacker.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) is None  # the limit is checked before the token is even parsed
    # a different account is unaffected, so the bucket really is per account
    assert (await redeem(db, victim.id, token)).json() == NEUTRAL
    assert await linked_to(db, world) == victim.id


async def test_redeem_fails_closed_when_the_limiter_errors(db, world, broken_redis):
    token = await mint(db, world)
    caller = await mk_user(db, world.org.id, 580, last="Zebraquill")
    r = await redeem(db, caller.id, token)
    assert r.status_code == 200 and r.json() == NEUTRAL  # same neutral answer as every other outcome
    assert await linked_to(db, world) is None
    assert (await token_rows(db))[0].used_at is None  # nothing consumed, nothing audited against the recipient


async def test_every_redeem_failure_answers_the_same_bytes(db, world, monkeypatch):
    token = await mint(db, world)
    caller = await mk_user(db, world.org.id, 590, verified=False, last="Zebraquill")
    answers = []
    answers.append(await redeem(db, caller.id, "junk"))                       # unparsable
    answers.append(await redeem(db, caller.id, tamper(token, m=999)))         # forged
    answers.append(await redeem(db, caller.id, token))                        # mailbox not proven
    row = (await token_rows(db))[0]
    row.expires_at = utcnow() - timedelta(seconds=1)
    await db.commit()
    answers.append(await redeem(db, caller.id, token))                        # row expired
    for r in answers:
        assert (r.status_code, r.text, dict(r.headers)) == (
            answers[0].status_code, answers[0].text, dict(answers[0].headers))
    assert answers[0].json() == NEUTRAL
    assert answers[0].headers["cache-control"] == "private, no-store"
    assert await linked_to(db, world) is None
