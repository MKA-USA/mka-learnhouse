"""M2: ``GET /mka/profile/me`` must not tell a self-claim hit from a miss. While a claim is in flight (a provisional
link, a pending claim, or a recent claim attempt) the answer carries no roster-derived AMC ID, majlis, region or
tanzeem and ONE neutral ``claim_status: "pending"``. Confirmed links are unchanged. Synthetic data only."""

from unittest.mock import AsyncMock, patch

import pytest

from src.services.mka.member_link import link_member
from src.tests.security_mka.conftest import PROFILE_BASE, mk_user, put_profile, session_client
from src.tests.security_mka.test_sec_self_claim_oracle import (  # noqa: F401  (autouse fixture)
    AUSTIN_AMC, DALLAS_AMC, INACTIVE_AMC, ROSTER_MARKERS, UNKNOWN_AMC, _no_background_ownership_email, every_outcome,
)

SENSITIVE = ("amc_id", "majlis", "region", "tanzeem")


async def get_me(db, uid):
    async with session_client(db, uid) as c:
        return await c.get(f"{PROFILE_BASE}/me")


async def test_hit_and_miss_answer_identically_on_get_profile_me(db, world):
    await every_outcome(db, world)
    answers = {uid: (await get_me(db, uid)) for uid in (400, 401, 402, 403, 404, 406, 407)}
    for uid, r in answers.items():
        assert r.status_code == 200, (uid, r.text)
    bodies = {uid: r.json() for uid, r in answers.items()}
    first = bodies[400]  # the provisional HIT
    for uid, body in bodies.items():
        assert body == first, (uid, body, first)  # hit, mismatch, unknown, inactive, contested, taken, rate limited
    assert first["complete"] is True and first["claim_status"] == "pending"
    for key in SENSITIVE:
        assert first[key] is None, key
    for uid, r in answers.items():
        for marker in ROSTER_MARKERS:
            assert marker not in r.text, (uid, marker)


async def test_a_provisional_hit_does_not_reveal_the_roster_row(db, world):
    holder = await mk_user(db, world.org.id, 430, "Zebraquill")
    await put_profile(db, holder.id, DALLAS_AMC, majlis="Austin")  # the roster row is Dallas / Gulf
    body = (await get_me(db, holder.id)).json()
    assert body["majlis"] is None and body["region"] is None and body["amc_id"] is None
    assert DALLAS_AMC not in (await get_me(db, holder.id)).text and "Dallas" not in (await get_me(db, holder.id)).text


async def test_a_confirmed_link_is_unchanged(db, world):
    member = world.row("dallas")
    user = await mk_user(db, world.org.id, 431, "Zebraquill")
    with patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        assert await link_member(db, member.id, user.id, "admin", None)
    body = (await get_me(db, user.id)).json()
    assert body["amc_id"] == DALLAS_AMC and body["majlis"] == "Dallas" and body["region"] == "Gulf"
    assert "claim_status" not in body


async def test_a_user_who_never_claimed_sees_their_own_profile(db, world):
    user = await mk_user(db, world.org.id, 432, "Probesmith")
    r = await put_profile(db, user.id, None, majlis="Austin")
    assert r.status_code == 200
    body = (await get_me(db, user.id)).json()
    assert body["majlis"] == "Austin" and body["region"] and "claim_status" not in body


@pytest.mark.parametrize("amc", [UNKNOWN_AMC, INACTIVE_AMC, AUSTIN_AMC])
async def test_a_failed_attempt_looks_like_a_hit(db, world, amc):
    user = await mk_user(db, world.org.id, 433, "Nobody")
    await put_profile(db, user.id, amc, majlis="Boston")
    body = (await get_me(db, user.id)).json()
    assert body["claim_status"] == "pending" and all(body[k] is None for k in SENSITIVE)


# --- PUT /mka/profile/me is neutral too (round 2) -----------------------------------------------------------------


async def test_every_put_answer_is_neutral_while_a_claim_is_in_flight(db, world):
    """Hit, mismatch, unknown, inactive, contested, taken and rate limited all answer with the same blanked profile."""
    results = await every_outcome(db, world)
    for name, r in results.items():
        assert r.status_code == 200, (name, r.text)
        body = r.json()
        assert body["claim_status"] == "pending" and body["complete"] is True, (name, body)
        for key in SENSITIVE:
            assert body[key] is None, (name, key)
        for marker in ROSTER_MARKERS:
            assert marker not in r.text, (name, marker)
    assert len({r.text for r in results.values()}) == 1


async def test_second_and_later_saves_stay_neutral(db, world):
    holder = await mk_user(db, world.org.id, 440, "Zebraquill")
    first = await put_profile(db, holder.id, DALLAS_AMC, majlis="Austin")  # provisional hit
    for _ in range(2):  # no AMC ID this time: still in flight, still neutral
        again = await put_profile(db, holder.id, None, majlis="Boston")
        assert again.status_code == 200
        assert again.json()["claim_status"] == "pending"
        assert again.json()["majlis"] is None and again.json()["amc_id"] is None and again.json()["region"] is None
    miss = await mk_user(db, world.org.id, 441, "Nobodyatall")
    await put_profile(db, miss.id, AUSTIN_AMC, majlis="Austin")
    again_miss = await put_profile(db, miss.id, None, majlis="Boston")
    assert again_miss.text == (await put_profile(db, holder.id, None, majlis="Boston")).text
    assert first.json()["claim_status"] == "pending"


async def test_a_user_who_never_claimed_still_gets_their_profile_back_from_put(db, world):
    user = await mk_user(db, world.org.id, 442, "Probesmith")
    r = await put_profile(db, user.id, None, majlis="Austin")
    assert r.json()["majlis"] == "Austin" and "claim_status" not in r.json()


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
