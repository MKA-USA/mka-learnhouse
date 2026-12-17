"""Org API tokens: rollups only, never rows, and never a management action.

``member_reports.member_report`` drops ``rows`` when ``scope.source == "token"``, and ``resolve_scope`` gives a token
``Scope("all", <its own org>, "token")`` — which ``can_manage_any`` and ``scope_manages_member`` both refuse. These
tests drive the REAL auth path (a bearer token, no dependency overrides), so the token rights cap, the org binding
and the plan gate are all in play.
"""

import pytest

from src.tests.security_mka.conftest import (
    audits, claim_token_of, members, mk_user, profile_of, reload, state_snapshot, token_client,
    token_client_with_id, token_rows,
)

REPORT = "/report?org_slug={slug}&course_uuid=course_sec_general"
AGGREGATE_KEYS = {"course", "rollup", "lessons"}
LEAKS = ("Zebraquill", "Yarrowmint", "Windrift", "Sunmarsh", "Crossvault",
         "roster01.secret", "roster02.secret", "roster03.secret", "003SEC0000000",
         '"rows"', '"user_id"', '"sf_contact_id"', '"last_name"', '"email"', '"amc_id"', '"first_name"')


@pytest.fixture
async def seeded(db, world):
    """A pending claim, a link and a provisional link, so a token that leaked rows would have rows to leak."""
    from src.tests.security_mka.test_sec_tiers import queue_world

    rows = await queue_world(db, world)
    return rows


async def test_a_token_gets_the_report_rollup_and_no_rows(db, world, seeded):
    async with await token_client(db, world.org.id) as c:
        r = await c.get(f"/api/v1/mka/members{REPORT.format(slug=world.org.slug)}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == AGGREGATE_KEYS, sorted(body)
    assert "rows" not in body
    assert body["rollup"]["overall"]["total"] == 4  # the rollup really covers the seeded roster
    assert body["course"]["course_uuid"] == "course_sec_general" and body["lessons"]
    for value in LEAKS:
        assert value not in r.text, value


async def test_a_read_only_token_gets_the_same_rollup_and_nothing_more(db, world, seeded):
    """``TOKEN_READ`` (courses + assignments read) is enough for the report; the row suppression does not depend on
    the token being read-only."""
    async with await token_client(db, world.org.id, update=False) as c:
        r = await c.get(f"/api/v1/mka/members{REPORT.format(slug=world.org.slug)}")
    assert r.status_code == 200, r.text
    assert set(r.json()) == AGGREGATE_KEYS
    async with await token_client(db, world.org.id, update=True, name="full") as c:
        r2 = await c.get(f"/api/v1/mka/members{REPORT.format(slug=world.org.slug)}")
    assert r2.status_code == 200 and set(r2.json()) == AGGREGATE_KEYS
    assert r.json()["rollup"] == r2.json()["rollup"]


async def test_a_token_is_refused_on_the_queue_and_on_every_decision(db, world, seeded):
    """The id-based endpoints answer 422 ("org_slug is required for API-token access", raised by ``resolve_scope``
    before any scope decision) rather than 403. Both are refusals; what matters is that nothing is read, decided,
    linked or audited — hence the strict ``state_snapshot`` comparison below."""
    before = await state_snapshot(db)
    claim = (await reload(db, seeded["provisional_claim"])).id
    for update in (False, True):  # Full Access buys imports, not member management
        async with await token_client(db, world.org.id, update=update, name=f"mgmt{int(update)}") as c:
            base = "/api/v1/mka/members"
            for path in (f"?org_slug={world.org.slug}", f"?org_slug={world.org.slug}&state=pending",
                         f"?org_slug={world.org.slug}&state=all", f"?org_slug={world.org.slug}&state=linked",
                         f"/courses?org_slug={world.org.slug}"):
                r = await c.get(f"{base}{path}")
                assert r.status_code == 403, (update, path, r.text)
                for value in ("Zebraquill", "Yarrowmint", "9001001", "003SEC0000000"):
                    assert value not in r.text
            for path, kw in ((f"/claims/{claim}/approve", {}), (f"/claims/{claim}/reject", {}),
                             (f"/{world.mid('dallas')}/claim-link", {}),
                             (f"/{world.mid('dallas')}/link", {"json": {"user_id": 1}}),
                             (f"/{world.mid('dallas')}/unlink", {})):
                r = await c.post(f"{base}{path}", **kw)
                assert r.status_code == 403 and r.json() == {"detail": "Not allowed"}, (update, path, r.text)
                assert "token=" not in r.text
                for value in ("Zebraquill", "Yarrowmint", "9001001", "003SEC0000000"):
                    assert value not in r.text
            r = await c.put(f"{base}/courses?org_slug={world.org.slug}", json=[])
            assert r.status_code == 403, r.text
    assert await token_rows(db) == []
    assert await state_snapshot(db) == before
    assert (await reload(db, seeded["provisional_claim"])).status == "pending"


async def test_the_self_claim_hook_refuses_token_principals(db, world, seeded):
    """/mka/profile is mounted behind ``get_non_api_token_user``, so a token cannot submit an AMC ID at all."""
    async with await token_client(db, world.org.id, update=True, name="claim") as c:
        r = await c.put("/api/v1/mka/profile/me", json={"majlis": "Dallas", "amc_id": "9001001"})
        assert r.status_code == 403, r.text
        assert (await reload(db, world.row("dallas"))).user_id is None


async def test_a_token_principal_cannot_redeem_a_link_for_the_account_it_collides_with(db, world, seeded):
    victim = await mk_user(db, world.org.id, 60, "Victimprobe")  # verified, in the org, never asked for anything
    mint = await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/claim-link")
    assert mint.status_code == 200, mint.text
    link_token = claim_token_of(mint.json()["url"])

    async with await token_client_with_id(db, world.org.id, victim.id) as c:
        r = await c.post("/api/v1/mka/members/claim/redeem", json={"token": link_token})

    # redeem needs a user session: an API-token principal is refused outright, and nothing is written for the account
    # whose id the token row collides with
    assert r.status_code == 403 and "user session is required" in r.text, r.text
    row = await reload(db, world.row("dallas"))
    assert row.user_id is None, f"an API token linked the roster row to account {row.user_id}"
    assert row.link_status is None and row.claim_method is None
    victim_profile = await profile_of(db, victim.id)
    assert victim_profile is None or victim_profile.amc_id is None
    assert await audits(db, "linked") == []
    assert await audits(db, "claim_link_rejected") == []  # nothing attributed to the colliding account either
    assert (await token_rows(db))[0].used_at is None  # the link was not even consumed


async def test_a_token_cannot_reach_another_orgs_report(db, world, seeded):
    async with await token_client(db, world.org.id, name="xorg") as c:
        r = await c.get(f"/api/v1/mka/members{REPORT.format(slug=world.other_org.slug)}")
        assert r.status_code == 403, r.text
        for value in ("Crossvault", "roster91.secret", "9002001"):
            assert value not in r.text
        # and org 2's own member-wide course is not reachable through org 1's token either
        r = await c.get(f"/api/v1/mka/members/report?org_slug={world.org.slug}&course_uuid=course_sec_org2")
        assert r.status_code == 404, r.text
        # no org_slug at all: 422, never a guess
        assert (await c.get("/api/v1/mka/members/report?course_uuid=course_sec_general")).status_code == 422


async def test_a_token_report_courses_list_carries_no_identity(db, world, seeded):
    async with await token_client(db, world.org.id, name="courses") as c:
        r = await c.get(f"/api/v1/mka/members/report/courses?org_slug={world.org.slug}")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert {row["course_uuid"] for row in rows} == {"course_sec_general", "course_sec_tabligh"}
    for row in rows:
        assert set(row) == {"course_uuid", "name", "department"}
    for value in ("Zebraquill", "roster01.secret", "003SEC0000000", "9001001"):
        assert value not in r.text


async def test_a_token_cannot_mint_a_link_even_with_full_access(db, world, seeded):
    """``scope_manages_member`` refuses ``source == "token"`` outright, so no rights preset reaches a claim link."""
    before = await state_snapshot(db)
    async with await token_client(db, world.org.id, update=True, name="mint") as c:
        for key in ("dallas", "austin", "boston"):
            r = await c.post(f"/api/v1/mka/members/{world.mid(key)}/claim-link")
            assert r.status_code == 403 and r.json() == {"detail": "Not allowed"}, (key, r.text)
    assert await token_rows(db) == []
    assert await state_snapshot(db) == before
