"""Maintainer exclusion: an org Maintainer (role 2) resolves to scope ``all`` / ``maintainer_role`` and must be
refused on every member-management surface AND on whole-roster member reports and department goals (M5).

The interesting actor is ``maintainer_qaid``: a maintainer who ALSO holds a real Majlis-Qaid identity attribute.
``resolve_scope`` answers ``admin_role`` for the role before it ever looks at attributes, and
``scope_manages_member`` then narrows ``admin_role`` to ``is_admin`` — so the role gate must win and the Qaid
attribute must grant nothing.
"""

import pytest

from src.tests.security_mka.conftest import (
    members, mk_user, pending_claim, reload, state_snapshot, token_rows,
)

MAINTAINERS = ("maintainer", "maintainer_qaid")
QUEUE_STATES = ("unclaimed", "pending", "linked", "all")
IMPORT_FILE = {"file": ("members.csv", b"First Name,Last Name\nA,B\n", "text/csv")}


@pytest.fixture
async def claims(db, world):
    """One pending claim per maintained Majlis, so a refusal has something real to refuse."""
    out = {}
    for key, uid in (("dallas", 300), ("austin", 301)):
        out[key] = await pending_claim(db, world.row(key), (await mk_user(db, world.org.id, uid)).id)
    return out


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_read_the_queue(db, world, name, claims):
    for state in QUEUE_STATES:
        r = await members(db, world.uid(name), "get", f"?org_slug={world.org.slug}&state={state}")
        assert r.status_code == 403, (state, r.text)
        assert "Zebraquill" not in r.text and "9001001" not in r.text


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_decide_a_claim(db, world, name, claims):
    before = await state_snapshot(db)
    for key in ("dallas", "austin"):  # maintainer_qaid is even the Dallas Qaid: the role still wins
        for verb in ("approve", "reject"):
            r = await members(db, world.uid(name), "post", f"/claims/{claims[key].id}/{verb}")
            assert r.status_code == 403, (key, verb, r.text)
    assert await state_snapshot(db) == before
    for key in ("dallas", "austin"):
        assert (await reload(db, claims[key])).status == "pending"
        assert (await reload(db, world.row(key))).user_id is None


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_mint_a_claim_link(db, world, name):
    before = await state_snapshot(db)
    for key in ("dallas", "austin", "boston"):
        r = await members(db, world.uid(name), "post", f"/{world.mid(key)}/claim-link")
        assert r.status_code == 403, (key, r.text)
        assert "token=" not in r.text
    assert await token_rows(db) == []
    assert await state_snapshot(db) == before


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_link_or_unlink(db, world, name):
    target = await mk_user(db, world.org.id, 310)
    holder = await mk_user(db, world.org.id, 311)
    linked = world.row("boston")
    linked.user_id, linked.link_status = holder.id, "confirmed"
    await db.commit()
    before = await state_snapshot(db)
    assert (await members(db, world.uid(name), "post", f"/{world.mid('dallas')}/link",
                          json={"user_id": target.id})).status_code == 403
    assert (await members(db, world.uid(name), "post", f"/{world.mid('boston')}/unlink")).status_code == 403
    assert await state_snapshot(db) == before
    assert (await reload(db, linked)).user_id == holder.id


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_manage_the_member_wide_course_list(db, world, name):
    before = await state_snapshot(db)
    assert (await members(db, world.uid(name), "get", f"/courses?org_slug={world.org.slug}")).status_code == 403
    r = await members(db, world.uid(name), "put", f"/courses?org_slug={world.org.slug}",
                      json=[{"course_uuid": "course_sec_general"}])
    assert r.status_code == 403, r.text
    assert await state_snapshot(db) == before
    # control: an admin can, so the 403 is the role gate
    assert (await members(db, world.admin.id, "get", f"/courses?org_slug={world.org.slug}")).status_code == 200


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_import_the_roster(db, world, name):
    before = await state_snapshot(db)
    r = await members(db, world.uid(name), "post", f"/import?org_slug={world.org.slug}&apply=true",
                      files=IMPORT_FILE)
    assert r.status_code == 403, r.text
    assert await state_snapshot(db) == before


@pytest.mark.parametrize("name", MAINTAINERS)
async def test_a_maintainer_cannot_read_member_reports(db, world, name):
    """Owner decision 2026-12-18 (M5): the whole-roster tier is org admins + national Sadr / Motamid / Aitmad only.
    (Supersedes the earlier "documented exception" that let a maintainer read org-wide reports.)"""
    r = await members(db, world.uid(name), "get",
                      f"/report?org_slug={world.org.slug}&course_uuid=course_sec_general")
    assert r.status_code == 403, r.text
    assert (await members(db, world.uid(name), "get",
                          f"/report/courses?org_slug={world.org.slug}")).status_code == 403
