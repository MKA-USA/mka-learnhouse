"""Identity-tier leakage on EVERY GET endpoint of ``/mka/members``.

The tiers are server-enforced (``member_identity``): a Majlis Qaid gets first name, surname and AMC ID; a regional
Qaid gets first name, last INITIAL and AMC ID; an org-wide or department viewer gets first name and AMC ID only.
``last_name``, the roster mailbox, ``user_id`` and ``sf_contact_id`` never leave the Majlis tier — and
``sf_contact_id`` never leaves the server at all.

Each case asserts three things, because one alone proves nothing:
1. the EXACT key set of every row (an extra key is the leak);
2. the forbidden VALUES are absent from the raw response text (an exact key set can still smuggle a value inside
   ``account_name``);
3. the viewer really did receive the rows it is entitled to (an empty list satisfies 1 and 2 vacuously).
"""

import pytest

from src.tests.security_mka.conftest import (
    members, mk_member, mk_user, pending_claim,
)

QUEUE_ROW_BASE = {"id", "majlis", "region", "state"}
REPORT_ROW_BASE = {"member_id", "state", "steps_done", "steps_total", "majlis", "region"}
COURSE_ROW_KEYS = {"course_uuid", "name", "department"}

IDENTITY_KEYS = {
    "majlis": {"first_name", "last_name", "amc_id"},
    "region": {"first_name", "last_initial", "amc_id"},
    "all": {"first_name", "amc_id"},
}
REPORT_IDENTITY_EXTRA = {"majlis": {"email", "claimed", "confirmed"}, "region": set(), "all": set()}

CLAIM_FULL = {"id", "account_name", "account_email", "created_at", "last_name_matches", "reason",
              "auto_confirms_at"}
CLAIM_REDUCED = CLAIM_FULL - {"account_email"}

# Roster surnames / mailboxes / Salesforce ids of the seeded world, plus the claimants' surname and mailbox.
ROSTER_SURNAMES = ("Zebraquill", "Yarrowmint", "Windrift", "Sunmarsh", "Crossvault")
ROSTER_MAILBOXES = ("roster01.secret", "roster02.secret", "roster03.secret", "roster04.secret", "roster91.secret")
SF_CONTACT_FRAGMENT = "003SEC0000000"
CLAIMANT_MARKERS = ("Probesmith", "Claimholder", ".probe@example.invalid", '"account_email"')

# Never returned by any endpoint, at any tier: the Salesforce contact id and every column the roster keeps for
# itself.
NEVER = (SF_CONTACT_FRAGMENT, '"user_id"', '"sf_contact_id"', '"sf_email"', '"halqa"', '"tanzeem"',
         '"last_import_id"', '"claim_epoch"', '"provisional_until"', '"claimed_at"', '"decided_by"')
# Everything below the Majlis tier: no roster surname, no roster mailbox, no ``last_name`` key.
NON_MAJLIS = ROSTER_SURNAMES + ROSTER_MAILBOXES + ('"last_name"',)
# Viewers with no ``full_account_view``: the claimant is named by first name + initial, never by mailbox.
NON_FULL_CLAIM = CLAIMANT_MARKERS + ('"last_name"',)

# viewer -> values that must not appear anywhere in that viewer's response text
FORBIDDEN = {
    "qaid_dallas": NEVER,
    "qaid_austin": NEVER,
    "qaid_boston": NEVER,
    "rq_gulf": NEVER + NON_MAJLIS + NON_FULL_CLAIM,
    "rq_northeast": NEVER + NON_MAJLIS + NON_FULL_CLAIM,
    # an org ADMIN keeps ``full_account_view`` (the claimant's own mailbox), but never the roster identity
    "admin": NEVER + NON_MAJLIS,
    "mohtamim_tabligh": NEVER + NON_MAJLIS + NON_FULL_CLAIM,
    "national_sadr": NEVER + NON_MAJLIS + NON_FULL_CLAIM,
    "maintainer": NEVER + NON_MAJLIS + NON_FULL_CLAIM,
}


async def queue_world(db, world):
    """Seed one row per queue state so every tab has something to inspect for each viewer."""
    claimant = await mk_user(db, world.org.id, 320, "Claimholder")
    await pending_claim(db, world.row("dallas"), claimant.id, reason="last_name_mismatch")

    linked_user = await mk_user(db, world.org.id, 321, "Claimholder")
    austin = world.row("austin")
    austin.user_id, austin.link_status, austin.claim_method = linked_user.id, "confirmed", "admin"
    await db.commit()

    # a provisional link: the pending row carries auto_confirms_at
    provisional_user = await mk_user(db, world.org.id, 322, "Claimholder")
    extra = await mk_member(db, world.org.id, 5, majlis="Dallas", region="Gulf", first="Firdevs",
                            last="Dallasonly", amc="9001005", user_id=provisional_user.id,
                            link_status="provisional", provisional_days=12)
    provisional = await pending_claim(db, extra, provisional_user.id, reason="provisional_link")
    world.roster["provisional_dallas"] = extra  # so world.mid("provisional_dallas") resolves like the seeded rows
    return {"pending_dallas": world.row("dallas"), "linked_austin": austin,
            "unclaimed_boston": world.row("boston"), "provisional_dallas": extra,
            "provisional_claim": provisional}


def report_path(org, uuid="course_sec_general"):
    return f"/report?org_slug={org.slug}&course_uuid={uuid}"


# ---------------------------------------------------------------------------
# GET "" (the Qaid queue: unclaimed / pending / linked / all)
# ---------------------------------------------------------------------------

# viewer -> (tier, claim key set, or None when the queue must refuse them outright)
QUEUE_VIEWERS = {
    "qaid_dallas": ("majlis", CLAIM_FULL),
    "qaid_austin": ("majlis", CLAIM_FULL),
    "qaid_boston": ("majlis", CLAIM_FULL),
    "rq_gulf": ("region", CLAIM_REDUCED),
    "rq_northeast": ("region", CLAIM_REDUCED),
}
QUEUE_REFUSED = ("mohtamim_tabligh", "national_sadr", "maintainer", "maintainer_qaid")


@pytest.mark.parametrize("name", sorted(QUEUE_VIEWERS) + ["admin"])
@pytest.mark.parametrize("state", ["unclaimed", "pending", "linked", "all"])
async def test_queue_row_keys_and_leaks_by_tier(db, world, state, name):
    await queue_world(db, world)
    uid = world.admin.id if name == "admin" else world.uid(name)
    tier, claim_keys = QUEUE_VIEWERS.get(name, ("all", CLAIM_FULL))
    if state == "linked":  # the linked tab maps accounts to roster rows: org-wide scopes only
        if name != "admin":
            assert (await members(db, uid, "get",
                                  f"?org_slug={world.org.slug}&state={state}")).status_code == 403
            return
    r = await members(db, uid, "get", f"?org_slug={world.org.slug}&state={state}")
    assert r.status_code == 200, r.text
    rows = r.json()
    if name == "admin":
        assert rows, "an admin must see rows in every tab, or nothing below is proven"
    for row in rows:
        extra = {"link_status"} if row["state"] == "linked" else set()
        extra |= {"claim"} if row["state"] == "pending" else set()
        if tier == "majlis" and row["state"] in ("unclaimed", "pending"):  # owner decision 2026-12-20: the roster email
            extra |= {"email"}
        assert set(row) == QUEUE_ROW_BASE | IDENTITY_KEYS[tier] | extra, row
        if row["state"] == "pending":
            assert set(row["claim"]) == claim_keys, row["claim"]
            assert isinstance(row["claim"]["last_name_matches"], bool)
    for value in FORBIDDEN[name]:
        assert value not in r.text, value


@pytest.mark.parametrize("name", QUEUE_REFUSED)
async def test_the_queue_refuses_org_wide_and_department_viewers(db, world, name):
    """``can_manage_any`` admits superadmins, org ADMINs and majlis/region Qaideen only. A department Mohtamim or a
    national attribute holder has report scope but no member-management scope."""
    await queue_world(db, world)
    for state in ("unclaimed", "pending", "linked", "all"):
        r = await members(db, world.uid(name), "get", f"?org_slug={world.org.slug}&state={state}")
        assert r.status_code == 403, (state, r.text)
        assert not any(value in r.text for value in ROSTER_SURNAMES + ROSTER_MAILBOXES)


async def test_the_majlis_tier_really_does_carry_the_surname(db, world):
    """Positive control: if the Majlis tier stopped returning ``last_name`` / the roster mailbox, every negative
    assertion in this file would go green for the wrong reason."""
    await queue_world(db, world)
    r = await members(db, world.uid("qaid_dallas"), "get", f"?org_slug={world.org.slug}&state=pending")
    assert r.status_code == 200
    rows = {row["id"]: row for row in r.json()}
    dallas = rows[world.mid("dallas")]
    assert dallas["last_name"] == "Zebraquill" and dallas["first_name"] == "Aydin"
    assert dallas["amc_id"] == "9001001"
    assert dallas["claim"]["account_email"].endswith("@example.invalid")
    assert dallas["claim"]["account_name"] == "U Claimholder"
    provisional = rows[world.mid("provisional_dallas")]
    assert provisional["claim"]["reason"] == "provisional_link"
    assert provisional["claim"]["auto_confirms_at"]


async def test_the_region_tier_shows_an_initial_and_never_a_surname(db, world):
    await queue_world(db, world)
    r = await members(db, world.uid("rq_gulf"), "get", f"?org_slug={world.org.slug}&state=all")
    rows = {row["id"]: row for row in r.json()}
    assert set(rows) == {world.mid("dallas"), world.mid("austin"), world.mid("provisional_dallas")}
    assert rows[world.mid("dallas")]["last_initial"] == "Z."
    assert rows[world.mid("austin")]["last_initial"] == "Y."
    assert "Zebraquill" not in r.text and "Yarrowmint" not in r.text
    # the claimant is named by first name + initial only, and has no mailbox at this tier
    assert rows[world.mid("dallas")]["claim"]["account_name"] == "U C."
    assert "account_email" not in rows[world.mid("dallas")]["claim"]
    assert "Claimholder" not in r.text


async def test_the_org_wide_tier_drops_the_surname_for_admins_too(db, world):
    await queue_world(db, world)
    r = await members(db, world.admin.id, "get", f"?org_slug={world.org.slug}&state=all")
    assert r.status_code == 200
    rows = {row["id"]: row for row in r.json()}
    assert set(rows) == {world.mid("dallas"), world.mid("austin"), world.mid("boston"),
                         world.mid("provisional_dallas")}
    for row in rows.values():
        assert "last_name" not in row and "last_initial" not in row
    for value in ROSTER_SURNAMES + ROSTER_MAILBOXES + (SF_CONTACT_FRAGMENT,):
        assert value not in r.text, value
    # an org ADMIN does see the claimant in full (that is the queue's own rule, not a roster leak)
    assert rows[world.mid("dallas")]["claim"]["account_email"].endswith("@example.invalid")


# ---------------------------------------------------------------------------
# GET /report
# ---------------------------------------------------------------------------

REPORT_VIEWERS = {
    "qaid_dallas": ("majlis", "course_sec_general", {"dallas", "provisional_dallas"}),
    "qaid_austin": ("majlis", "course_sec_general", {"austin"}),
    "qaid_boston": ("majlis", "course_sec_general", {"boston"}),
    "rq_gulf": ("region", "course_sec_general", {"dallas", "austin", "provisional_dallas"}),
    "rq_northeast": ("region", "course_sec_general", {"boston"}),
    "mohtamim_tabligh": ("all", "course_sec_tabligh",
                         {"dallas", "austin", "boston", "provisional_dallas"}),
    "national_sadr": ("all", "course_sec_general", {"dallas", "austin", "boston", "provisional_dallas"}),
    # maintainer: NOT here any more (owner decision 2026-12-18, M5); see test_sec_national_tier.py
    "admin": ("all", "course_sec_general", {"dallas", "austin", "boston", "provisional_dallas"}),
}


@pytest.mark.parametrize("name", sorted(REPORT_VIEWERS))
async def test_report_row_keys_and_leaks_by_tier(db, world, name):
    await queue_world(db, world)
    tier, uuid, expected = REPORT_VIEWERS[name]
    uid = world.admin.id if name == "admin" else world.uid(name)
    r = await members(db, uid, "get", report_path(world.org, uuid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"course", "rollup", "lessons", "rows"}
    rows = body["rows"]
    # non-vacuous: the viewer got exactly the members their scope covers
    assert {row["amc_id"] for row in rows} == {world.row(key).amc_id for key in expected}
    allowed = REPORT_ROW_BASE | IDENTITY_KEYS[tier] | REPORT_IDENTITY_EXTRA[tier]
    for row in rows:
        assert set(row) == allowed, row
    for value in FORBIDDEN[name]:
        assert value not in r.text, value


async def test_the_majlis_report_tier_really_does_carry_surname_and_mailbox(db, world):
    """Positive control for the report tiers."""
    await queue_world(db, world)
    r = await members(db, world.uid("qaid_dallas"), "get", report_path(world.org))
    rows = {row["amc_id"]: row for row in r.json()["rows"]}
    assert rows["9001001"]["last_name"] == "Zebraquill"
    assert rows["9001001"]["email"] == "roster01.secret@example.invalid"
    assert rows["9001001"]["claimed"] is False  # a pending claim, no link yet
    assert rows["9001005"]["claimed"] is True and rows["9001005"]["confirmed"] is False  # provisional


async def test_the_region_report_tier_has_no_mailbox_and_no_surname(db, world):
    await queue_world(db, world)
    r = await members(db, world.uid("rq_gulf"), "get", report_path(world.org))
    rows = {row["amc_id"]: row for row in r.json()["rows"]}
    assert rows["9001001"]["last_initial"] == "Z."
    for key in ("email", "last_name", "claimed", "confirmed"):
        assert key not in rows["9001001"], key
    for value in ROSTER_SURNAMES + ROSTER_MAILBOXES:
        assert value not in r.text, value


@pytest.mark.parametrize("name", ("mohtamim_tabligh", "national_sadr", "admin"))
async def test_the_org_wide_report_tier_is_first_name_and_amc_only(db, world, name):
    await queue_world(db, world)
    uuid = "course_sec_tabligh" if name == "mohtamim_tabligh" else "course_sec_general"
    uid = world.admin.id if name == "admin" else world.uid(name)
    r = await members(db, uid, "get", report_path(world.org, uuid))
    assert r.status_code == 200, r.text
    for row in r.json()["rows"]:
        assert set(row) == REPORT_ROW_BASE | {"first_name", "amc_id"}
        assert row["amc_id"] and row["first_name"]
    for value in ROSTER_SURNAMES + ROSTER_MAILBOXES + (SF_CONTACT_FRAGMENT, '"last_initial"', '"email"'):
        assert value not in r.text, value


async def test_a_department_viewer_cannot_open_another_departments_report(db, world):
    await queue_world(db, world)
    uid = world.uid("mohtamim_tabligh")
    assert (await members(db, uid, "get", report_path(world.org, "course_sec_general"))).status_code == 403
    assert (await members(db, uid, "get", report_path(world.org, "course_sec_org2"))).status_code == 404
    assert (await members(db, world.member.id, "get", report_path(world.org))).status_code == 403


async def test_report_rollups_and_lessons_carry_no_identity_at_any_tier(db, world):
    """The aggregate part of the report is what an API token also gets, so it must be identity-free on its own."""
    await queue_world(db, world)
    for name in ("qaid_dallas", "rq_gulf", "admin"):
        uid = world.admin.id if name == "admin" else world.uid(name)
        r = await members(db, uid, "get", report_path(world.org))
        body = r.json()
        aggregate = {"course": body["course"], "rollup": body["rollup"], "lessons": body["lessons"]}
        blob = repr(aggregate)
        for value in ROSTER_SURNAMES + ROSTER_MAILBOXES + (SF_CONTACT_FRAGMENT,):
            assert value not in blob, (name, value)
        assert set(body["course"]) == {"course_uuid", "name", "lessons_total"}
        assert set(body["rollup"]) == {"overall", "by_region", "by_majlis"}
        for lesson in body["lessons"]:
            assert set(lesson) == {"activity_uuid", "name", "chapter", "completed", "completion_rate",
                                   "by_region", "by_majlis"}


# ---------------------------------------------------------------------------
# GET /report/courses and GET /courses
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(REPORT_VIEWERS))
async def test_report_courses_rows_carry_no_identity(db, world, name):
    await queue_world(db, world)
    uid = world.admin.id if name == "admin" else world.uid(name)
    r = await members(db, uid, "get", f"/report/courses?org_slug={world.org.slug}")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert rows, name
    for row in rows:
        assert set(row) == COURSE_ROW_KEYS, row
    for value in ROSTER_SURNAMES + ROSTER_MAILBOXES + (SF_CONTACT_FRAGMENT,):
        assert value not in r.text, value
    # a department viewer only ever sees their own department's member-wide course
    if name == "mohtamim_tabligh":
        assert [row["course_uuid"] for row in rows] == ["course_sec_tabligh"]


async def test_the_member_wide_course_list_is_admin_only(db, world):
    await queue_world(db, world)
    r = await members(db, world.admin.id, "get", f"/courses?org_slug={world.org.slug}")
    assert r.status_code == 200, r.text
    for row in r.json():
        assert set(row) == COURSE_ROW_KEYS, row
    for name in list(QUEUE_VIEWERS) + list(QUEUE_REFUSED) + ["org2_admin"]:
        # every one of them asks for ORG 1's list: org 2's own admin has no authority there either
        assert (await members(db, world.uid(name), "get",
                              f"/courses?org_slug={world.org.slug}")).status_code == 403, name
    assert (await members(db, world.member.id, "get",
                          f"/courses?org_slug={world.org.slug}")).status_code == 403


async def test_no_endpoint_echoes_the_caller_scope_or_another_orgs_roster(db, world):
    """``Scope.source`` is documented as never returned to clients, and org 2's roster must not appear in any org 1
    response whatever the viewer."""
    await queue_world(db, world)
    paths = (
        f"?org_slug={world.org.slug}&state=all",
        report_path(world.org),
        f"/report/courses?org_slug={world.org.slug}",
        f"/courses?org_slug={world.org.slug}",
    )
    for uid in (world.admin.id, world.uid("qaid_dallas"), world.uid("rq_gulf"),
                world.uid("mohtamim_tabligh")):
        for path in paths:
            r = await members(db, uid, "get", path)
            assert r.status_code in (200, 403), (path, r.text)
            for value in ("Crossvault", "roster91.secret", "attribute_filter", "admin_role",
                          "superadmin", '"source"', '"filter_value"', "course_sec_org2"):
                assert value not in r.text, (path, value)
