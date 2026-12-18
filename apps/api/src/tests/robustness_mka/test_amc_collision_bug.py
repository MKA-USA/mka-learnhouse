"""MKA fork: regression test for the AMC-ID unique-index collision the seeded fuzzer once found (seed 13).

The scenario: a row that is REJECTED with ``amc_held_by_other_contact`` keeps the AMC ID it already holds, so that
ID must not be handed to another row in the same file. ``run_import`` therefore decides rejections BEFORE it
considers any ID freed, repeating until nothing changes. Dry run and apply share that code path.

Roster, then file (``partial=true``, standard column order):

    seeded:  003000000000000001 -> AMC 101
             003000000000000004 -> AMC 104
             003000000000000005 -> AMC 105
    file:    003000000000000004,101,...   (wants 101, which untouched ...0001 still holds: rejected, keeps 104)
             003000000000000005,104,...   (wants 104, which ...0004 keeps: rejected too)

Guaranteed behaviour: both rows are rejected, nothing moves, the apply never raises (HTTP 200, not 500), and the dry
run reports exactly what the apply does.
"""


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

async def seed(db, org, rows=SEEDED):
    await run_import(db, org.id, parse_salesforce_csv(csv_bytes(rows)), apply=True, partial=False, actor_user_id=1)


async def test_a_rejected_amc_move_does_not_free_its_id(db, org):
    """Service level: ...0004 is rejected and keeps 104, so ...0005 cannot take it: both are rejected, nothing collides."""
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
    """HTTP level: the same file answers 200 with both rejects, never a 500."""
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


async def test_the_dry_run_of_the_colliding_file_matches_the_apply(db, org):
    """The dry run is the operator's only pre-flight check, so it reports exactly what the apply does (two rejects,
    no update) and writes nothing."""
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


async def test_a_legitimate_amc_swap_is_still_applied(db, org):
    """Control: with 101 free (no untouched holder), both moves are legitimate and the two-phase write handles the
    swap. Proves only the rejected row, not AMC movement in general, keeps its ID."""
    await seed(db, org, rows=[member_row(4, amc="104"), member_row(5, amc="105")])
    report = await run_import(
        db, org.id, parse_salesforce_csv(csv_bytes([member_row(4, amc="105"), member_row(5, amc="104")])),
        apply=True, partial=True, actor_user_id=1,
    )
    assert report.rejects == [] and report.updated == 2
    assert {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)} == {cid(4): "105", cid(5): "104"}
