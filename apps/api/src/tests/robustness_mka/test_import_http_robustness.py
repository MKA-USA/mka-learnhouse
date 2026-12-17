"""MKA fork: HTTP-level robustness of ``POST /mka/members/import`` — size gate, malformed CSV, and
the hygiene of every 422 the endpoint can produce.

The 422 detail is the only free text a caller gets back from a rejected file, so it is asserted
against the three fixed templates the parser can emit and checked for synthetic PII.
"""

import pytest
from sqlmodel import select

from src.db.mka_member import MkaMemberImport
from src.routers.mka_members import MAX_IMPORT_BYTES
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

# Synthetic PII that must never come back in an error detail.
PII_EMAIL = "jane.q.public@roster.invalid"
PII_EMAIL_LOCAL = "jane.q.public"
PII_CONTACT = cid(987654321)

SAFE_DETAIL_PREFIXES = (
    "The file is empty",
    "Missing required column(s):",
    "The file is not valid CSV:",
)

DATA_LINE = ",".join(
    [PII_CONTACT, "101", "Jane", "Public", PII_EMAIL, "Chicago", "Khadim", "Active", "2026-12-01", "H-1"]
)


def upload(payload: bytes, *, name: str = "members.csv", content_type: str = "text/csv"):
    return {"file": (name, payload, content_type)}


def assert_no_pii(response) -> None:
    body = response.text
    assert PII_EMAIL not in body
    assert PII_EMAIL_LOCAL not in body
    assert PII_CONTACT not in body


def sized_bad_csv(total: int) -> bytes:
    """Exactly ``total`` bytes whose header row is wrong, so the size gate decides the answer and the
    parse fails fast (the parser raises on the header before it ever reads the filler)."""
    head = b"not_a_roster_header,another_column\n"
    assert total > len(head)
    return head + b"x" * (total - len(head))


def padded(payload: bytes, total: int) -> bytes:
    assert len(payload) <= total
    return payload + b"\n" * (total - len(payload))


# --- size gate ----------------------------------------------------------------------------------------------------


async def test_exactly_the_cap_is_not_refused_for_size(admin_client, org):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug}, files=upload(sized_bad_csv(MAX_IMPORT_BYTES))
    )
    assert r.status_code == 422, r.text  # refused for its header, not for its size
    assert r.json()["detail"].startswith("Missing required column(s):")


async def test_one_byte_over_the_cap_is_413(admin_client, org, db):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug}, files=upload(sized_bad_csv(MAX_IMPORT_BYTES + 1))
    )
    assert r.status_code == 413, r.text
    assert r.json()["detail"] == "File too large (10 MB max)"
    assert await all_members(db, org.id) == []
    assert (await db.execute(select(MkaMemberImport))).scalars().all() == []


async def test_twice_the_cap_is_refused_before_the_parser_runs(admin_client, org):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug}, files=upload(sized_bad_csv(MAX_IMPORT_BYTES * 2))
    )
    assert r.status_code == 413  # never 422 (parser) and never 500


async def test_a_well_formed_file_one_byte_over_the_cap_is_413(admin_client, org, db):
    payload = padded(csv_bytes([member_row(1)]), MAX_IMPORT_BYTES + 1)
    assert len(payload) == MAX_IMPORT_BYTES + 1
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug, "apply": "true"}, files=upload(payload)
    )
    assert r.status_code == 413
    assert await all_members(db, org.id) == []


# --- malformed CSV ------------------------------------------------------------------------------------------------


async def test_a_malformed_quote_in_the_header_is_422_not_500(admin_client, org):
    """An unterminated quote swallows the rest of the file into one cell, so no required column is
    found: a clean 422, never a 500."""
    payload = raw_bytes('"' + HEADER_LINE + "\n" + DATA_LINE + "\n")
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug}, files=upload(payload))
    assert r.status_code == 422, r.text
    assert r.json()["detail"].startswith("Missing required column(s):")
    assert_no_pii(r)


async def test_a_malformed_quote_in_a_data_row_is_a_clean_reject_not_500(admin_client, org, db):
    """The quote is never closed, so that row swallows everything after it. One per-row reject and a
    200 report — no exception, no 500, nothing stored."""
    payload = raw_bytes(
        HEADER_LINE + "\n"
        + f'{cid(1)},101,"Smith, Lee,a@roster.invalid,Chicago,Khadim,Active,2026-01-01,\n'
        + f"{cid(2)},102,Ok,Row,b@roster.invalid,Dallas,Khadim,Active,2026-01-01,\n"
    )
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug, "apply": "true"}, files=upload(payload))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] == 0
    assert [(x["contact_id"], x["reason"]) for x in body["rejects"]] == [(cid(1), "missing_tanzeem")]
    assert await all_members(db, org.id) == []


async def test_a_swallowed_tail_deactivates_the_members_it_never_reached(admin_client, org, db):
    """DOCUMENTED CURRENT BEHAVIOUR, pinned so any change is a deliberate one: on a FULL export a
    stray quote hides every later row, and rows the file does not mention are deactivated (never
    deleted). Running the dry run first is what surfaces this."""
    seeded = parse_salesforce_csv(csv_bytes([member_row(1), member_row(2), member_row(3)]))
    await run_import(db, org.id, seeded, apply=True, partial=False, actor_user_id=1)
    payload = raw_bytes(
        HEADER_LINE + "\n"
        + f'{cid(1)},101,"Smith, Lee,a@roster.invalid,Chicago,Khadim,Active,2026-01-01,\n'
        + f"{cid(2)},102,Ok,Row,b@roster.invalid,Dallas,Khadim,Active,2026-01-01,\n"
        + f"{cid(3)},103,Gone,Row,c@roster.invalid,Chicago,Khadim,Active,2026-01-01,\n"
    )
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug, "apply": "true"}, files=upload(payload))
    assert r.status_code == 200, r.text
    members = {m.sf_contact_id: m for m in await all_members(db, org.id)}
    assert set(members) == {cid(1), cid(2), cid(3)}  # nothing was deleted
    assert members[cid(1)].active is True
    assert members[cid(2)].active is False and members[cid(3)].active is False


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("empty", b""),
        ("newlines-only", b"\n\n\n"),
        ("all-256-bytes", bytes(range(256)) * 40),
        ("utf16-ish", b"\xff\xfe\x00\x01binary\x00garbage"),
        ("zip-magic", b"PK\x03\x04notreallyazipbutbinary"),
        ("wrong-header", raw_bytes("foo,bar\n1,2\n")),
        ("no-header", raw_bytes(DATA_LINE + "\n")),
    ],
)
async def test_non_roster_payloads_are_422_and_never_500(admin_client, org, db, name, payload):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug},
        files=upload(payload, name="m.bin", content_type="application/octet-stream"),
    )
    assert r.status_code == 422, f"{name}: {r.text}"
    assert r.json()["detail"].startswith(SAFE_DETAIL_PREFIXES), f"{name}: {r.text}"
    assert await all_members(db, org.id) == []


async def test_a_missing_file_part_is_422(admin_client, org, db):
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug})
    assert r.status_code == 422
    assert await all_members(db, org.id) == []


async def test_an_unknown_org_slug_is_404_and_writes_nothing(admin_client, org, db):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": "no-such-org"}, files=upload(csv_bytes([member_row(1)]))
    )
    assert r.status_code == 404
    assert await all_members(db, org.id) == []


# --- dry run over HTTP --------------------------------------------------------------------------------------------


async def test_apply_defaults_to_false_and_writes_no_roster_rows(admin_client, org, db):
    payload = csv_bytes([member_row(1), member_row(2)])
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug}, files=upload(payload))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True and body["created"] == 2
    assert body["automatch"] is None  # automatch only runs on a real apply
    assert await all_members(db, org.id) == []

    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug, "apply": "false"}, files=upload(payload))
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert await all_members(db, org.id) == []

    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug, "apply": "true"}, files=upload(payload))
    assert r.status_code == 200 and r.json()["dry_run"] is False
    assert len(await all_members(db, org.id)) == 2


async def test_a_dry_run_still_records_its_import_row(admin_client, org, db):
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug}, files=upload(csv_bytes([member_row(1)])))
    assert r.status_code == 200 and r.json()["dry_run"] is True
    imports = (await db.execute(select(MkaMemberImport))).scalars().all()
    assert len(imports) == 1 and imports[0].dry_run is True
    assert imports[0].counts["created"] == 1
    assert await all_members(db, org.id) == []


# --- error hygiene ------------------------------------------------------------------------------------------------


PII_PAYLOADS = {
    "missing-column": raw_bytes("contact_id,amc_id,first_name\n" + DATA_LINE + "\n"),
    "no-header": raw_bytes(DATA_LINE + "\n" + DATA_LINE.replace("101", "102") + "\n"),
    "malformed-header-quote": raw_bytes('"' + HEADER_LINE + "\n" + DATA_LINE + "\n"),
    "oversize-field": csv_bytes([member_row(1, first="x" * 200_000, email=PII_EMAIL, contact=PII_CONTACT)]),
    "empty": b"",
    "binary": b"\xff\xfe" + PII_EMAIL.encode() + b"\x00" + PII_CONTACT.encode(),
}


@pytest.mark.parametrize("name", sorted(PII_PAYLOADS))
async def test_no_422_detail_echoes_an_email_or_a_contact_id(admin_client, org, db, name):
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug}, files=upload(PII_PAYLOADS[name]))
    assert r.status_code == 422, f"{name}: {r.text}"
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail.startswith(SAFE_DETAIL_PREFIXES), f"{name}: {detail!r}"
    assert_no_pii(r)
    assert await all_members(db, org.id) == []


async def test_the_413_detail_is_a_fixed_string(admin_client, org):
    payload = padded(csv_bytes([member_row(1, email=PII_EMAIL, contact=PII_CONTACT)]), MAX_IMPORT_BYTES + 1)
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug}, files=upload(payload))
    assert r.status_code == 413
    assert r.json()["detail"] == "File too large (10 MB max)"
    assert_no_pii(r)


async def test_the_success_report_still_carries_contact_ids_by_design(admin_client, org):
    """The hygiene boundary is the ERROR detail: a 200 report has to name the rows it rejected or the
    operator cannot fix the file. Pinned so tightening it is a conscious change."""
    payload = csv_bytes([member_row(1), member_row(2, majlis="Atlantis")])
    r = await admin_client.post(IMPORT_URL, params={"org_slug": org.slug, "apply": "true"}, files=upload(payload))
    assert r.status_code == 200, r.text
    assert [x["contact_id"] for x in r.json()["rejects"]] == [cid(2)]
    assert r.headers["cache-control"] == "private, no-store"
