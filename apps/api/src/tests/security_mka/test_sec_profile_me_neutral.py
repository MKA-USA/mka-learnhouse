"""M2: ``GET`` / ``PUT /mka/profile/me`` must not tell a self-claim hit from a miss, now or later.

A provisional link writes nothing to the profile (``link_member``), so the learner-facing answer needs no blanking and no
``claim_status``: it is the account's own stored profile, byte for byte, whatever the claim did. The test moves the
clock (by aging every claim and audit row, then running the expiry sweep) to day 31 and day 61, where a window-based
design would have started to differ by outcome. Synthetic data only."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import update

from src.db.mka_member import MkaMemberAudit, MkaMemberClaim, utcnow
from src.services.mka import member_queue as queue
from src.services.mka.member_link import link_member
from src.tests.security_mka.conftest import PROFILE_BASE, mk_user, put_profile, session_client
from src.tests.security_mka.test_sec_self_claim_oracle import (  # noqa: F401  (autouse fixture)
    AUSTIN_AMC, DALLAS_AMC, INACTIVE_AMC, ROSTER_MARKERS, UNKNOWN_AMC, _no_background_ownership_email, every_outcome,
)


async def get_me(db, uid):
    async with session_client(db, uid) as c:
        return await c.get(f"{PROFILE_BASE}/me")


async def advance(db, org_id, days):
    """Move the clock forward: age every claim and audit row, then run the expiry sweep (what a later request does)."""
    shift = timedelta(days=days)
    for claim in (await db.execute(MkaMemberClaim.__table__.select())).all():
        await db.execute(update(MkaMemberClaim).where(MkaMemberClaim.id == claim.id).values(created_at=claim.created_at - shift))
    for row in (await db.execute(MkaMemberAudit.__table__.select())).all():
        await db.execute(update(MkaMemberAudit).where(MkaMemberAudit.id == row.id).values(created_at=row.created_at - shift))
    await db.commit()
    await queue.expire_stale(db, org_id)


async def test_every_outcome_reads_back_identically_on_get_and_put(db, world):
    results = await every_outcome(db, world)
    texts = {r.text for r in results.values()}
    assert len(texts) == 1, texts  # PUT: hit, mismatch, unknown, inactive, contested, taken, rate limited
    for name, r in results.items():
        assert r.status_code == 200, (name, r.text)
        assert "claim_status" not in r.json(), name
        for marker in ROSTER_MARKERS:
            assert marker not in r.text, (name, marker)
    bodies = {uid: (await get_me(db, uid)).json() for uid in (400, 401, 402, 403, 404, 406, 407)}
    first = bodies[400]
    for uid, body in bodies.items():
        assert body == first, (uid, body, first)
    assert "claim_status" not in first


@pytest.mark.parametrize("days", [0, 31, 61])
async def test_hit_miss_and_no_attempt_stay_identical_as_the_clock_moves(db, world, days):
    """An unknown AMC, a last-name mismatch, a provisional hit that never auto-confirms and an account that never
    claimed: the same body on day 0, 31 and 61."""
    users = {
        "unknown": await mk_user(db, world.org.id, 450, "Nobodyatall"),
        "mismatch": await mk_user(db, world.org.id, 451, "Nottheright"),
        "hit": await mk_user(db, world.org.id, 452, "Zebraquill"),
        "none": await mk_user(db, world.org.id, 453, "Probesmith"),
    }
    ids = {k: u.id for k, u in users.items()}
    await put_profile(db, ids["unknown"], UNKNOWN_AMC, majlis="Austin")
    await put_profile(db, ids["mismatch"], AUSTIN_AMC, majlis="Austin")
    await put_profile(db, ids["hit"], DALLAS_AMC, majlis="Austin")  # provisional, no roster email notice: never auto-confirms
    await put_profile(db, ids["none"], None, majlis="Austin")
    if days:
        await advance(db, world.org.id, days)
    bodies = {k: (await get_me(db, uid)).json() for k, uid in ids.items()}
    assert len({str(b) for b in bodies.values()}) == 1, (days, bodies)
    assert bodies["hit"]["majlis"] == "Austin" and bodies["hit"]["amc_id"] is None
    assert "claim_status" not in bodies["hit"]
    # and a later PUT answers the same for each of them
    puts = {k: (await put_profile(db, uid, None, majlis="Austin")).text for k, uid in ids.items()}
    assert len(set(puts.values())) == 1, (days, puts)


async def test_a_confirmed_link_shows_the_roster_values(db, world):
    member = world.row("dallas")
    user = await mk_user(db, world.org.id, 431, "Zebraquill")
    with patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        assert await link_member(db, member.id, user.id, "admin", None)
    body = (await get_me(db, user.id)).json()
    assert body["amc_id"] == DALLAS_AMC and body["majlis"] == "Dallas" and body["region"] == "Gulf"


async def test_a_user_who_never_claimed_sees_their_own_profile(db, world):
    user = await mk_user(db, world.org.id, 432, "Probesmith")
    r = await put_profile(db, user.id, None, majlis="Austin")
    assert r.status_code == 200 and r.json()["majlis"] == "Austin" and r.json()["region"]
    assert (await get_me(db, user.id)).json()["majlis"] == "Austin"


async def test_a_provisional_hit_does_not_reveal_the_roster_row(db, world):
    holder = await mk_user(db, world.org.id, 430, "Zebraquill")
    await put_profile(db, holder.id, DALLAS_AMC, majlis="Austin")  # the roster row is Dallas / Gulf
    r = await get_me(db, holder.id)
    assert r.json()["majlis"] == "Austin" and r.json()["amc_id"] is None
    assert DALLAS_AMC not in r.text and "Dallas" not in r.text


@pytest.mark.parametrize("amc", [UNKNOWN_AMC, INACTIVE_AMC, AUSTIN_AMC])
async def test_a_failed_attempt_looks_like_no_attempt(db, world, amc):
    user = await mk_user(db, world.org.id, 433, "Nobody")
    await put_profile(db, user.id, amc, majlis="Boston")
    body = (await get_me(db, user.id)).json()
    assert body["majlis"] == "Boston" and "claim_status" not in body


async def test_the_tifl_answer_cannot_tell_a_provisional_hit_from_a_miss(db, world):
    """A provisionally linked account and a plain pending-claim account get the SAME answer to a Tifl save (no 422
    that only the hit sees); a CONFIRMED link keeps its roster lock."""
    hit = await mk_user(db, world.org.id, 443, "Zebraquill")
    await put_profile(db, hit.id, DALLAS_AMC)  # provisional hit
    miss = await mk_user(db, world.org.id, 444, "Nobodyatall")
    await put_profile(db, miss.id, AUSTIN_AMC)  # pending mismatch
    answers = []
    for uid in (hit.id, miss.id):
        async with session_client(db, uid) as c:
            r = await c.put(f"{PROFILE_BASE}/me", json={"majlis": "Dallas", "tanzeem": "tifl"})
        answers.append((r.status_code, r.text))
    assert answers[0] == answers[1], answers
    assert answers[0][0] == 200
