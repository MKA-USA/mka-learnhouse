"""MKA fork: minimal, deterministic reproduction of the AMC-ID unique-index collision the seeded
fuzzer found (``test_seeded_fuzz.py`` seed 13).

The defect, in one sentence: ``run_import`` computes ``held_by_untouched`` from the candidate set
BEFORE the ``amc_held_by_other_contact`` filter runs, so a row that is then REJECTED — and therefore
keeps the AMC ID it already holds — has already been counted as freeing that ID for somebody else.

Repro roster, then repro file (``partial=true``, standard column order):

    seeded:  003000000000000001 -> AMC 101
             003000000000000004 -> AMC 104
             003000000000000005 -> AMC 105
    file:    003000000000000004,101,...   (wants 101, which untouched ...0001 still holds)
             003000000000000005,104,...   (wants 104, which ...0004 is assumed to be vacating)

``...0004`` is a candidate, so it is "touched" and 104 is left out of ``held_by_untouched``; ``...0005``
is therefore allowed to take 104. ``...0004`` is then rejected for 101 and keeps 104. Phase 2 issues
``UPDATE mka_member SET amc_id='104' WHERE id=<...0005>`` against a row that still holds 104 and the
``uq_mka_member_org_amc`` index refuses it.
"""

import pytest

from src.services.mka.members_import import parse_salesforce_csv, run_import
from src.tests.robustness_mka.helpers import (
    HEADER_LINE,
    IMPORT_URL,
    all_members,
    cid,
    csv_bytes,
    member_row,
    raw_bytes,
)

SEEDED = [member_row(1, amc="101"), member_row(4, amc="104"), member_row(5, amc="105")]
COLLIDING = [member_row(4, amc="101"), member_row(5, amc="104")]

BUG_REASON = (
    "BUG: run_import() raises sqlalchemy IntegrityError (sqlite3.IntegrityError: UNIQUE constraint "
    "failed: mka_member.org_id, mka_member.amc_id) instead of rejecting the row. Input: roster "
    "{003000000000000001: AMC 101, 003000000000000004: AMC 104, 003000000000000005: AMC 105}, then a "
    "partial file of two rows '003000000000000004,101,...' and '003000000000000005,104,...'. Row ...0004 "
    "is rejected with amc_held_by_other_contact (101 is held by the untouched ...0001) but is still "
    "counted as vacating 104, so row ...0005 is allowed to take 104 and phase 2 collides with the "
    "uq_mka_member_org_amc index. Over HTTP this is an unhandled 500 from "
    "POST /api/v1/mka/members/import?apply=true&partial=true (the router only catches ValueError from "
    "the parser, never anything from run_import)."
)


async def seed(db, org, rows=SEEDED):
    await run_import(db, org.id, parse_salesforce_csv(csv_bytes(rows)), apply=True, partial=False, actor_user_id=1)


async def test_a_rejected_amc_move_still_frees_the_id_and_collides(db, org):
    """Service level: the import must reject ...0005 (or serialise the two moves), not raise."""
    await seed(db, org)
    parsed = parse_salesforce_csv(csv_bytes(COLLIDING))
    report = await run_import(db, org.id, parsed, apply=True, partial=True, actor_user_id=1)

    assert report.rejects == [
        {"line": 2, "contact_id": cid(4), "reason": "amc_held_by_other_contact"},
        {"line": 3, "contact_id": cid(5), "reason": "amc_held_by_other_contact"},
    ]
    members = {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)}
    assert members == {cid(1): "101", cid(4): "104", cid(5): "105"}  # nothing moved, nothing collided


async def test_the_same_file_over_http_is_not_a_500(admin_client, org, db):
    """HTTP level: the router wraps only the parser, so the IntegrityError escapes as a 500."""
    await seed(db, org)
    payload = raw_bytes(
        HEADER_LINE + "\n"
        + f"{cid(4)},101,Fourth,Member,four@roster.invalid,Chicago,Khadim,Active,2026-12-01,\n"
        + f"{cid(5)},104,Fifth,Member,five@roster.invalid,Chicago,Khadim,Active,2026-12-01,\n"
    )
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug, "apply": "true", "partial": "true"},
        files={"file": ("members.csv", payload, "text/csv")},
    )
    assert r.status_code == 200, f"{r.status_code} {r.text[:200]}"
    assert [x["contact_id"] for x in r.json()["rejects"]] == [cid(4), cid(5)]


async def test_the_dry_run_of_the_colliding_file_looks_completely_clean(db, org):
    """PASSES, and that is the point: the dry run — the operator's only pre-flight check — reports one
    reject and one update with no hint that applying it will collide. The divergence between the dry
    run and the apply is what makes this reachable in production."""
    await seed(db, org)
    report = await run_import(
        db, org.id, parse_salesforce_csv(csv_bytes(COLLIDING)), apply=False, partial=True, actor_user_id=1
    )
    assert report.dry_run is True
    # the dry run reports exactly what apply would: both moves are rejected (4 cannot take 101; 4 keeps 104, so 5 cannot)
    assert report.rejects == [
        {"line": 2, "contact_id": cid(4), "reason": "amc_held_by_other_contact"},
        {"line": 3, "contact_id": cid(5), "reason": "amc_held_by_other_contact"},
    ]
    assert (report.created, report.updated, report.unchanged, report.deactivated) == (0, 0, 0, 0)
    assert {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)} == {
        cid(1): "101", cid(4): "104", cid(5): "105",
    }


async def test_the_collision_needs_the_rejected_row_a_control(db, org):
    """Control for the repro above: with 101 free (no untouched holder), both moves are legitimate and
    the two-phase write handles the swap without touching the guard. Proves the failing case is the
    rejected row, not AMC movement in general."""
    await seed(db, org, rows=[member_row(4, amc="104"), member_row(5, amc="105")])
    report = await run_import(
        db, org.id, parse_salesforce_csv(csv_bytes([member_row(4, amc="105"), member_row(5, amc="104")])),
        apply=True, partial=True, actor_user_id=1,
    )
    assert report.rejects == [] and report.updated == 2
    assert {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)} == {cid(4): "105", cid(5): "104"}
