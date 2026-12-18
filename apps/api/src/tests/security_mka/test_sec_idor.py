"""IDOR on the MKA member roster: cross-unit (Majlis / region), cross-tenant (org) and unknown-id access.

Every refusal is asserted twice: the status code, and that the database did not move (``state_snapshot``). A 403
that still wrote something — or that answers differently for "not yours" and "does not exist" — is the bug these
tests are here to catch. Scopes are real: each viewer's authority comes from an identity-attribute row that
``compliance_scope.resolve_scope`` derives itself, never from a patched resolver.
"""

import pytest

from src.tests.security_mka.conftest import (
    claim_token_of, members, mk_member, mk_user, pending_claim, reload, state_snapshot, token_rows,
)

QUEUE_TABS = ("unclaimed", "pending", "all")
# A Majlis Qaid of Dallas and a regional Qaid of the Gulf: both manage Dallas, neither manages Austin or Boston.
MANAGEMENT_VERBS = ("approve", "reject")


async def two_claims(db, world, uids=(200, 201)):
    """One pending claim on the Dallas row and one on the Austin row, from two different accounts."""
    out = {}
    for key, uid in zip(("dallas", "austin"), uids):
        claimant = await mk_user(db, world.org.id, uid)
        out[key] = await pending_claim(db, world.row(key), claimant.id)
    return out


# ---------------------------------------------------------------------------
# Majlis boundary
# ---------------------------------------------------------------------------

async def test_queue_tabs_never_cross_a_majlis_boundary(db, world):
    await two_claims(db, world)
    await pending_claim(db, world.row("boston"), (await mk_user(db, world.org.id, 202)).id)
    own = await mk_member(db, world.org.id, 5, majlis="Dallas", region="Gulf", first="Firdevs",
                          last="Dallasonly", amc="9001005")
    uid = world.uid("qaid_dallas")
    for state in QUEUE_TABS:
        r = await members(db, uid, "get", f"?org_slug={world.org.slug}&state={state}")
        assert r.status_code == 200, r.text
        ids = {row["id"] for row in r.json()}
        assert not ids & {world.mid("austin"), world.mid("boston"), world.mid("org2_dallas")}, state
        for leaked in ("Yarrowmint", "Windrift", "Crossvault", "roster02.secret", "roster03.secret"):
            assert leaked not in r.text, f"{state} leaked {leaked}"
    # not vacuous: the Qaid's own Majlis is visible in both tabs that can hold it
    pending = (await members(db, uid, "get", f"?org_slug={world.org.slug}&state=pending")).json()
    assert {row["id"] for row in pending} == {world.mid("dallas")}
    unclaimed = (await members(db, uid, "get", f"?org_slug={world.org.slug}")).json()
    assert {row["id"] for row in unclaimed} == {own.id}


async def test_a_majlis_qaid_cannot_decide_another_majlis_claim(db, world):
    claims = await two_claims(db, world)
    boston_claimant = await mk_user(db, world.org.id, 203)
    claims["boston"] = await pending_claim(db, world.row("boston"), boston_claimant.id)
    before = await state_snapshot(db)
    for key in ("austin", "boston"):
        for verb in MANAGEMENT_VERBS:
            r = await members(db, world.uid("qaid_dallas"), "post", f"/claims/{claims[key].id}/{verb}")
            assert r.status_code == 403, (key, verb, r.text)
    assert await state_snapshot(db) == before  # nothing was decided, linked or audited


async def test_a_majlis_qaid_cannot_mint_a_link_for_another_majlis(db, world):
    before = await state_snapshot(db)
    for key in ("austin", "boston", "org2_dallas"):
        r = await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid(key)}/claim-link")
        assert r.status_code == 403, (key, r.text)
    assert await token_rows(db) == []
    assert await state_snapshot(db) == before
    # control: the same Qaid mints for their own Majlis
    r = await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/claim-link")
    assert r.status_code == 200, r.text
    assert claim_token_of(r.json()["url"])
    # an inactive row of their OWN Majlis is in scope but not claimable: 409, and still no token
    assert (await members(db, world.uid("qaid_dallas"), "post",
                          f"/{world.mid('dallas_inactive')}/claim-link")).status_code == 409


async def test_a_majlis_qaid_cannot_link_or_unlink_at_all(db, world):
    """Linking is an org-ADMIN power: a Qaid of the RIGHT Majlis still may not use it."""
    target = await mk_user(db, world.org.id, 204)
    before = await state_snapshot(db)
    assert (await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/link",
                          json={"user_id": target.id})).status_code == 403
    assert (await members(db, world.uid("qaid_dallas"), "post", f"/{world.mid('dallas')}/unlink")).status_code == 403
    assert await state_snapshot(db) == before


# ---------------------------------------------------------------------------
# Region boundary
# ---------------------------------------------------------------------------

async def test_a_regional_qaid_cannot_act_outside_their_region(db, world):
    gulf, northeast = world.uid("rq_gulf"), world.uid("rq_northeast")
    boston_claimant = await mk_user(db, world.org.id, 205)
    boston_claim = await pending_claim(db, world.row("boston"), boston_claimant.id)
    dallas_claimant = await mk_user(db, world.org.id, 206)
    dallas_claim = await pending_claim(db, world.row("dallas"), dallas_claimant.id)

    # minting: the Gulf Qaid reaches both Gulf Majlis, never the Northeast row (and vice versa)
    for key in ("dallas", "austin"):
        assert (await members(db, gulf, "post", f"/{world.mid(key)}/claim-link")).status_code == 200, key
        assert (await members(db, northeast, "post", f"/{world.mid(key)}/claim-link")).status_code == 403, key
    assert (await members(db, northeast, "post", f"/{world.mid('boston')}/claim-link")).status_code == 200
    assert (await members(db, gulf, "post", f"/{world.mid('boston')}/claim-link")).status_code == 403

    before = await state_snapshot(db)
    for verb in MANAGEMENT_VERBS:
        assert (await members(db, gulf, "post", f"/claims/{boston_claim.id}/{verb}")).status_code == 403
        assert (await members(db, northeast, "post", f"/claims/{dallas_claim.id}/{verb}")).status_code == 403
    assert await state_snapshot(db) == before

    # the queue itself is limited the same way, and is not empty for either viewer
    gulf_rows = (await members(db, gulf, "get", f"?org_slug={world.org.slug}&state=all")).json()
    ne_rows = (await members(db, northeast, "get", f"?org_slug={world.org.slug}&state=all")).json()
    assert {row["region"] for row in gulf_rows} == {"Gulf"} and gulf_rows
    assert {row["region"] for row in ne_rows} == {"Northeast"} and ne_rows


# ---------------------------------------------------------------------------
# Tenant boundary
# ---------------------------------------------------------------------------

async def test_org2_ids_are_dead_from_org1_sessions_and_vice_versa(db, world):
    """Org 2 also has a Dallas Majlis in the Gulf region, so a name-matching scope is not enough: the org must be
    the member's own."""
    org2_claimant = await mk_user(db, world.other_org.id, 210)
    org2_claim = await pending_claim(db, world.row("org2_dallas"), org2_claimant.id)
    org1_claimant = await mk_user(db, world.org.id, 211)
    org1_claim = await pending_claim(db, world.row("dallas"), org1_claimant.id)
    org1_admin_target = await mk_user(db, world.org.id, 212)
    before = await state_snapshot(db)

    for uid in (world.uid("qaid_dallas"), world.uid("rq_gulf"), world.admin.id):
        assert (await members(db, uid, "post", f"/{world.mid('org2_dallas')}/claim-link")).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('org2_dallas')}/link",
                              json={"user_id": org1_admin_target.id})).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('org2_dallas')}/unlink")).status_code == 403
        for verb in MANAGEMENT_VERBS:
            assert (await members(db, uid, "post", f"/claims/{org2_claim.id}/{verb}")).status_code == 403

    # and the mirror image: org 2's own admin and Dallas Qaid on org 1's rows
    for uid in (world.uid("org2_admin"), world.uid("org2_qaid_dallas")):
        assert (await members(db, uid, "post", f"/{world.mid('dallas')}/claim-link")).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('dallas')}/link",
                              json={"user_id": org1_claimant.id})).status_code == 403
        for verb in MANAGEMENT_VERBS:
            assert (await members(db, uid, "post", f"/claims/{org1_claim.id}/{verb}")).status_code == 403

    assert await state_snapshot(db) == before
    assert await token_rows(db) == []
    assert (await reload(db, world.row("org2_dallas"))).user_id is None


async def test_another_orgs_slug_is_refused_for_every_read(db, world):
    foreign = world.other_org.slug
    reads = (
        f"?org_slug={foreign}",
        f"?org_slug={foreign}&state=all",
        f"?org_slug={foreign}&state=pending",
        f"/report?org_slug={foreign}&course_uuid=course_sec_org2",
        f"/report/courses?org_slug={foreign}",
        f"/courses?org_slug={foreign}",
    )
    for uid in (world.admin.id, world.uid("qaid_dallas"), world.member.id):
        for path in reads:
            r = await members(db, uid, "get", path)
            assert r.status_code == 403, (uid, path, r.text)
            assert "Crossvault" not in r.text and "roster91" not in r.text
    # control: org 2's own admin reads org 2 and only org 2
    own = await members(db, world.uid("org2_admin"), "get", f"?org_slug={foreign}")
    assert own.status_code == 200 and {row["id"] for row in own.json()} == {world.mid("org2_dallas")}
    assert (await members(db, world.uid("org2_admin"), "get",
                          f"?org_slug={world.org.slug}")).status_code == 403


async def test_unknown_ids_are_refused_and_write_nothing(db, world):
    target = await mk_user(db, world.org.id, 220)
    before = await state_snapshot(db)
    for path, kw in (
        ("/claims/999999/approve", {}), ("/claims/999999/reject", {}),
        ("/999999/claim-link", {}), ("/999999/link", {"json": {"user_id": target.id}}),
        ("/999999/unlink", {}),
    ):
        r = await members(db, world.admin.id, "post", path, **kw)
        assert r.status_code == 403, (path, r.text)
    assert await state_snapshot(db) == before
    assert await token_rows(db) == []


async def test_a_foreign_and_an_unknown_id_answer_the_same(db, world):
    org2_claimant = await mk_user(db, world.other_org.id, 221)
    foreign_claim = await pending_claim(db, world.row("org2_dallas"), org2_claimant.id)
    unknown_claim = await members(db, world.admin.id, "post", "/claims/999999/approve")
    cross_claim = await members(db, world.admin.id, "post", f"/claims/{foreign_claim.id}/approve")
    assert (unknown_claim.status_code, cross_claim.status_code) == (403, 403)
    assert unknown_claim.json() == cross_claim.json(), (unknown_claim.text, cross_claim.text)

    unknown_member = await members(db, world.admin.id, "post", "/999999/claim-link")
    cross_member = await members(db, world.admin.id, "post", f"/{world.mid('org2_dallas')}/claim-link")
    assert (unknown_member.status_code, cross_member.status_code) == (403, 403)
    assert unknown_member.json() == cross_member.json(), (unknown_member.text, cross_member.text)


# ---------------------------------------------------------------------------
# Queue views that map accounts to roster rows
# ---------------------------------------------------------------------------

async def test_the_linked_tab_and_its_user_filter_are_admin_only(db, world):
    """``state=linked`` (and ``user_id=``) would hand a filtered Qaid the account <-> roster mapping of their whole
    unit, including rows nobody claimed through them."""
    holder = await mk_user(db, world.org.id, 230)
    row = world.row("dallas")
    row.user_id, row.link_status = holder.id, "confirmed"
    await db.commit()
    for uid in (world.uid("qaid_dallas"), world.uid("rq_gulf")):
        assert (await members(db, uid, "get", f"?org_slug={world.org.slug}&state=linked")).status_code == 403
        assert (await members(db, uid, "get",
                              f"?org_slug={world.org.slug}&user_id={holder.id}")).status_code == 403
        # the plain tabs still work, so this is the linked-view gate and not a broken scope
        assert (await members(db, uid, "get", f"?org_slug={world.org.slug}&state=pending")).status_code == 200
    ok = await members(db, world.admin.id, "get", f"?org_slug={world.org.slug}&state=linked&user_id={holder.id}")
    assert ok.status_code == 200 and [row["id"] for row in ok.json()] == [world.mid("dallas")]


async def test_department_and_national_viewers_read_reports_but_manage_nothing(db, world):
    """A department Mohtamim and a national Sadr hold org-wide REPORT scope. Neither may touch the roster: the
    management gate is ``scope_manages_member``, which only admits superadmins, org ADMINs and majlis/region
    Qaideen."""
    claimant = await mk_user(db, world.org.id, 240)
    claim = await pending_claim(db, world.row("dallas"), claimant.id)
    before = await state_snapshot(db)
    for name in ("mohtamim_tabligh", "national_sadr"):
        uid = world.uid(name)
        for state in QUEUE_TABS + ("linked",):
            assert (await members(db, uid, "get", f"?org_slug={world.org.slug}&state={state}")).status_code == 403
        for verb in MANAGEMENT_VERBS:
            assert (await members(db, uid, "post", f"/claims/{claim.id}/{verb}")).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('dallas')}/claim-link")).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('dallas')}/link",
                              json={"user_id": claimant.id})).status_code == 403
        assert (await members(db, uid, "post", f"/{world.mid('dallas')}/unlink")).status_code == 403
        # control: the same viewer DOES reach the report, so the 403s above are the management gate
        uuid = "course_sec_tabligh" if name == "mohtamim_tabligh" else "course_sec_general"
        assert (await members(db, uid, "get",
                              f"/report?org_slug={world.org.slug}&course_uuid={uuid}")).status_code == 200
    assert await state_snapshot(db) == before
    assert await token_rows(db) == []


@pytest.mark.parametrize("state", QUEUE_TABS)
async def test_a_plain_org_member_sees_no_roster_at_all(db, world, state):
    """``regular_user`` has no attributes and authored no course: scope ``none``."""
    await pending_claim(db, world.row("dallas"), (await mk_user(db, world.org.id, 250)).id)
    before = await state_snapshot(db)
    r = await members(db, world.member.id, "get", f"?org_slug={world.org.slug}&state={state}")
    assert r.status_code == 403, r.text
    assert "Zebraquill" not in r.text and "9001001" not in r.text
    assert await state_snapshot(db) == before


# ---------------------------------------------------------------------------
# the predicate itself (defence in depth behind resolve_scope)
# ---------------------------------------------------------------------------

async def test_the_management_predicate_is_org_bound_even_with_matching_unit_names(db, world):
    """Every endpoint above is saved by ``resolve_scope`` refusing a foreign org first. This asserts the layer
    underneath it: ``scope_manages_member`` must compare the org itself, because org 2 has a Dallas Majlis in the
    Gulf region too — a scope built for org 2 matches org 1's row on every unit name.

    ``superadmin`` and ``filtered`` scopes are the ones that matter: they return True without any further
    membership lookup, so a missing org comparison is an immediate cross-tenant grant."""
    from src.services.mka.compliance_scope import Scope
    from src.services.mka.member_claim_token import scope_manages_member

    org1_row, org2_row = world.row("dallas"), world.row("org2_dallas")
    assert (org1_row.majlis, org1_row.region) == (org2_row.majlis, org2_row.region) == ("Dallas", "Gulf")
    foreign = (
        Scope("all", world.other_org.id, "superadmin", 900),
        Scope("all", world.other_org.id, "admin_role", world.uid("org2_admin")),
        Scope("all", world.other_org.id, "attributes", world.uid("org2_qaid_dallas")),
        Scope("filtered", world.other_org.id, "attribute_filter", world.uid("org2_qaid_dallas"),
              filter_field="majlis", filter_value="Dallas"),
        Scope("filtered", world.other_org.id, "attribute_filter", 900, filter_field="region", filter_value="Gulf"),
    )
    for scope in foreign:
        assert not await scope_manages_member(db, scope, org1_row), scope
    # and the mirror image, plus the scopes that must never manage a member at all
    ours = (
        Scope("all", world.org.id, "superadmin", 900),
        Scope("all", world.org.id, "token"),
        Scope("all", world.org.id, "org_update_right", 901),
        Scope("all", world.org.id, "attributes", world.uid("national_sadr")),
        Scope("filtered", world.org.id, "attribute_filter", world.uid("mohtamim_tabligh"),
              filter_field="department", filter_value="tabligh"),
        Scope("own", world.org.id, "author", 902),
        Scope("none", world.org.id, "none", 903),
        Scope("filtered", world.org.id, "attribute_filter", world.uid("qaid_austin"),
              filter_field="majlis", filter_value="Austin"),
        Scope("filtered", world.org.id, "attribute_filter", world.uid("rq_northeast"),
              filter_field="region", filter_value="Northeast"),
    )
    for scope in ours:
        assert not await scope_manages_member(db, scope, org2_row), scope
    # control: the predicate is not simply always-False
    assert await scope_manages_member(
        db, Scope("filtered", world.org.id, "attribute_filter", world.uid("qaid_dallas"),
                  filter_field="majlis", filter_value="Dallas"), org1_row)
    assert await scope_manages_member(
        db, Scope("filtered", world.other_org.id, "attribute_filter", world.uid("org2_qaid_dallas"),
                  filter_field="majlis", filter_value="Dallas"), org2_row)
    assert await scope_manages_member(db, Scope("all", world.org.id, "admin_role", world.admin.id), org1_row)
    assert not await scope_manages_member(
        db, Scope("all", world.org.id, "admin_role", world.uid("maintainer")), org1_row)
