"""The self-claim oracle: ``PUT /mka/profile/me`` with an AMC ID, and the rate limits behind it.

The contract (``mka_profile.api_put_me`` and ``member_claim``'s module docstring) is that the caller cannot tell
what happened: one neutral ``"claim": "submitted"`` for a provisional link, a pending claim, a contested row, an
unknown AMC, an inactive row, an already-claimed row and a rate-limited attempt alike. Anything that differs
between those outcomes is an enumeration oracle over (AMC ID, surname) pairs, and the roster is the only thing that
can answer them.

Rate limits run against a REAL ``check_rate_limit`` over fakeredis (see ``conftest.fake_redis``): 5 per account per
day and 200 per IP per hour, failing CLOSED when the limiter errors.
"""

from unittest.mock import patch

import pytest
from sqlalchemy import select
from starlette.requests import Request

from src.services.mka.member_link import mask_amc
from src.db.mka_member import MkaMember
from src.services.mka.member_claim import claim_by_amc
from src.tests.security_mka.conftest import (
    OTHER_PUBLIC_IP, PUBLIC_IP, audits, mk_user, profile_of, put_profile, reload,
)

DALLAS_AMC = "9001001"
AUSTIN_AMC = "9001002"
BOSTON_AMC = "9001003"
INACTIVE_AMC = "9001004"
UNKNOWN_AMC = "7777777"


@pytest.fixture(autouse=True)
def _no_background_ownership_email():
    """The ownership email runs as a fire-and-forget task with its own session on the same bind. With the test
    engine's single shared connection, its failure rollback could undo this test's rows mid-run (flaky). The oracle
    is about claim responses, not mail, so the task is not scheduled here."""
    with patch("src.services.mka.member_claim._schedule_ownership_email"):
        yield

# Every marker that would tell the caller which roster row answered.
ROSTER_MARKERS = ("Zebraquill", "Yarrowmint", "Windrift", "Sunmarsh", "Crossvault",
                  "roster01.secret", "roster02.secret", "roster03.secret", "roster04.secret",
                  "003SEC0000000", "Aydin", "Baran", "Cemal", "Derya")


def client_request(ip=PUBLIC_IP) -> Request:
    """A request whose direct peer is a public address, so ``mka_client_ip`` returns it as-is and the real per-IP
    bucket is used (the same construction ``member_claim``'s own tests use)."""
    return Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b"",
                    "client": (ip, 1)})


# ---------------------------------------------------------------------------
# the oracle
# ---------------------------------------------------------------------------

async def every_outcome(db, world):
    """Drive one request per documented outcome and return ``{name: (response, expected db effect)}``.

    The order matters: ``contested`` needs the Dallas row already provisionally held, and ``confirmed`` needs the
    Boston row hard-linked."""
    out = {}
    holder = await mk_user(db, world.org.id, 400, "Zebraquill")
    out["match"] = await put_profile(db, holder.id, DALLAS_AMC)          # provisional link + pending claim
    out["mismatch"] = await put_profile(db, (await mk_user(db, world.org.id, 401, "Nottheright")).id, AUSTIN_AMC)
    out["unknown"] = await put_profile(db, (await mk_user(db, world.org.id, 402, "Zebraquill")).id, UNKNOWN_AMC)
    out["inactive"] = await put_profile(db, (await mk_user(db, world.org.id, 403, "Sunmarsh")).id, INACTIVE_AMC)
    out["contested"] = await put_profile(db, (await mk_user(db, world.org.id, 404, "Zebraquill")).id, DALLAS_AMC)

    boston = world.row("boston")
    boston_holder = await mk_user(db, world.org.id, 405, "Windrift")
    boston.user_id, boston.link_status, boston.claim_method = boston_holder.id, "confirmed", "admin"
    await db.commit()
    out["confirmed"] = await put_profile(db, (await mk_user(db, world.org.id, 406, "Windrift")).id, BOSTON_AMC)

    limited = await mk_user(db, world.org.id, 407, "Yarrowmint")  # would MATCH the Austin row if it got through
    for i in range(5):  # exhaust this account's 5/day on rows that do not exist
        await put_profile(db, limited.id, f"700000{i}")
    out["rate_limited"] = await put_profile(db, limited.id, AUSTIN_AMC)
    return out


async def test_every_outcome_answers_200_with_the_same_neutral_claim(db, world):
    for name, response in (await every_outcome(db, world)).items():
        assert response.status_code == 200, (name, response.text)
        assert response.json()["claim"] == "submitted", (name, response.text)


async def test_no_roster_identity_leaks_out_of_the_self_claim_hook(db, world):
    """Whatever happened, the response is the caller's OWN profile: no roster surname, mailbox, Salesforce id or
    member id of any row — including the row that was just linked."""
    for name, response in (await every_outcome(db, world)).items():
        for marker in ROSTER_MARKERS:
            assert marker not in response.text, (name, marker)
        assert "sf_contact_id" not in response.text and "member" not in response.text


async def test_the_response_body_is_identical_for_every_outcome(db, world):
    bodies = {name: (r.status_code, r.text) for name, r in (await every_outcome(db, world)).items()}
    assert len(set(bodies.values())) == 1, bodies


async def test_each_outcome_writes_exactly_what_the_spec_says(db, world):
    """The neutral answer must not mean 'nothing happened': the database side of each outcome is the specified
    one."""
    await every_outcome(db, world)
    dallas = await reload(db, world.row("dallas"))
    assert (dallas.user_id, dallas.link_status, dallas.claim_method) == (400, "provisional", "signup_amc")
    assert dallas.provisional_until is not None
    assert (await profile_of(db, 400)).amc_id is None  # M2: a provisional link writes no roster value to the profile

    austin = await reload(db, world.row("austin"))
    assert austin.user_id is None and austin.link_status is None  # the rate-limited attempt linked nothing
    boston = await reload(db, world.row("boston"))
    assert boston.user_id == 405  # the confirmed holder kept the row
    inactive = await reload(db, world.row("dallas_inactive"))
    assert inactive.user_id is None

    from src.db.mka_member import MkaMemberClaim

    rows = list((await db.execute(select(MkaMemberClaim).order_by(MkaMemberClaim.id))).scalars().all())
    by_user = {c.user_id: c for c in rows}
    assert (by_user[400].reason, by_user[400].status) == ("provisional_link", "pending")
    assert (by_user[401].reason, by_user[401].status) == ("last_name_mismatch", "pending")
    assert (by_user[404].reason, by_user[404].status) == ("contested_provisional", "pending")
    assert {402, 403, 405, 406, 407} & set(by_user) == set()  # unknown, inactive, confirmed, rate limited: no claim


# ---------------------------------------------------------------------------
# rate limits
# ---------------------------------------------------------------------------

async def test_the_per_account_limit_triggers_at_five_and_stays_neutral(db, world):
    """5 self-claims per account per day. The 6th is refused silently — same answer, no link, no claim."""
    caller = await mk_user(db, world.org.id, 410, "Zebraquill")
    for i in range(5):
        r = await put_profile(db, caller.id, f"710000{i}")  # unknown AMC: consumes the bucket, links nothing
        assert r.status_code == 200 and r.json()["claim"] == "submitted"
    sixth = await put_profile(db, caller.id, DALLAS_AMC)  # now the row that WOULD match
    assert sixth.status_code == 200 and sixth.json()["claim"] == "submitted"
    assert (await reload(db, world.row("dallas"))).user_id is None
    assert [a.action for a in await audits(db)][-1] == "rate_limited"
    assert await profile_of(db, caller.id) is not None
    assert (await profile_of(db, caller.id)).amc_id is None


async def test_the_per_ip_limit_triggers_at_two_hundred(db, world):
    """200 self-claims per IP per hour: one mosque behind one address still gets through, the 201st does not.
    Driven through ``claim_by_amc`` (the production entry point) against the real limiter."""
    users = [await mk_user(db, world.org.id, 500 + i, "Zebraquill") for i in range(201)]
    for user in users[:200]:
        await claim_by_amc(db, client_request(PUBLIC_IP), user, UNKNOWN_AMC, "profile_gate")
    # the 201st from that IP: the surname matches and the row is free, so only the IP bucket can stop it
    await claim_by_amc(db, client_request(PUBLIC_IP), users[200], DALLAS_AMC, "profile_gate")
    assert (await reload(db, world.row("dallas"))).user_id is None  # the 201st linked nothing
    assert [a.action for a in await audits(db)][-1] == "rate_limited"
    # a different IP is unaffected: the bucket really is per IP
    other = await mk_user(db, world.org.id, 799, "Zebraquill")
    await claim_by_amc(db, client_request(OTHER_PUBLIC_IP), other, DALLAS_AMC, "profile_gate")
    assert (await reload(db, world.row("dallas"))).user_id == other.id


async def test_a_broken_limiter_fails_closed_and_stays_neutral(db, world, broken_redis):
    """No limiter, no claim: an error must never open the gate, and must never change the answer."""
    caller = await mk_user(db, world.org.id, 420, "Zebraquill")
    r = await put_profile(db, caller.id, DALLAS_AMC)
    assert r.status_code == 200 and r.json() == {
        "complete": True, "majlis": None, "region": None, "mobile": None,
        "amc_id": None, "tanzeem": None, "claim_status": "pending", "claim": "submitted",
    }
    assert (await reload(db, world.row("dallas"))).user_id is None
    assert [a.action for a in await audits(db)] == ["rate_limit_unavailable"]
    assert (await db.execute(select(MkaMember).where(MkaMember.user_id.is_not(None)))).first() is None


async def test_a_limited_answer_names_neither_the_limit_nor_the_row(db, world, broken_redis):
    """A caller must not be able to tell 'limited' from 'no such row': a distinguishable refusal would make the
    limiter itself the oracle."""
    limited = await put_profile(db, (await mk_user(db, world.org.id, 430, "Zebraquill")).id, DALLAS_AMC)
    assert limited.status_code == 200, limited.text
    assert limited.json() == {
        "complete": True, "majlis": None, "region": None, "mobile": None,
        "amc_id": None, "tanzeem": None, "claim_status": "pending", "claim": "submitted",
    }
    for marker in ("rate", "limit", "unavailable", "error", "redis", "429"):
        assert marker not in limited.text.lower(), marker
    for marker in ROSTER_MARKERS:
        assert marker not in limited.text, marker


async def test_the_audit_trail_keeps_the_masked_amc_but_never_reaches_the_caller(db, world):
    """``claim_pending`` records the submitted AMC (masked: ``***`` + last 4) and the member id it matched (it has to, for the Qaid). That
    must stay server-side: the member id of the matched row is never echoed to the claimant."""
    caller = await mk_user(db, world.org.id, 440, "Nottheright")
    response = await put_profile(db, caller.id, DALLAS_AMC)
    rows = [a for a in await audits(db) if a.action == "claim_pending"]
    assert rows and f"amc={mask_amc(DALLAS_AMC)}" in rows[0].reason
    assert DALLAS_AMC not in rows[0].reason  # only the masked tail is kept (issue #74)
    assert rows[0].member_id == world.mid("dallas")
    assert set(response.json()) == {"complete", "majlis", "region", "mobile", "amc_id", "tanzeem", "claim_status", "claim"}
    assert str(world.mid("dallas")) not in response.text
