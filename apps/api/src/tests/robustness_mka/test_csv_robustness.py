"""MKA fork: robustness of the Salesforce roster CSV parse and import.

Everything here drives the real ``parse_salesforce_csv`` / ``run_import`` / ``POST /mka/members/import``
with hostile-but-plausible exports. No product code is patched or bypassed.
"""

from datetime import timedelta

import pytest
from sqlmodel import select

from src.db.mka_member import MkaMember, utcnow
from src.services.mka.members_import import (
    KHADIM_TANZEEM_VALUES,
    MEMBER_CSV_COLUMNS,
    ParsedImport,
    parse_salesforce_csv,
    run_import,
)
from src.tests.robustness_mka.helpers import (
    FIELD_ORDER,
    HEADER_LINE,
    all_imports,
    all_members,
    cid,
    csv_bytes,
    do_import,
    member_row,
    raw_bytes,
    snapshot,
)


async def apply_parsed(db, org, parsed, **kw):
    kw.setdefault("apply", True)
    kw.setdefault("partial", False)
    kw.setdefault("actor_user_id", 1)
    return await run_import(db, org.id, parsed, **kw)


# --- byte-level input ---------------------------------------------------------------------------------------------


async def test_utf8_bom_is_stripped_and_the_file_still_imports(db, org):
    data = csv_bytes([member_row(1), member_row(2)], bom=True)
    assert data.startswith(b"\xef\xbb\xbf")
    parsed = parse_salesforce_csv(data)
    assert [r.sf_contact_id for r in parsed.rows] == [cid(1), cid(2)]
    report = await apply_parsed(db, org, parsed)
    assert report.created == 2 and report.rejects == []


async def test_crlf_line_endings_leave_no_carriage_return_in_any_field(db, org):
    parsed = parse_salesforce_csv(csv_bytes([member_row(1, halqa="H-1")], line_sep="\r\n"))
    assert len(parsed.rows) == 1 and parsed.rejects == []
    row = parsed.rows[0]
    for value in (row.sf_contact_id, row.amc_id, row.first_name, row.last_name, row.sf_email,
                  row.majlis, row.tanzeem, row.sf_status, row.halqa):
        assert "\r" not in (value or "")
    assert row.halqa == "H-1"
    report = await apply_parsed(db, org, parsed)
    assert report.created == 1 and (await all_members(db, org.id))[0].halqa == "H-1"


async def test_cr_only_line_endings_never_raise_anything_but_value_error():
    """A classic-Mac export: either it parses or it is refused. Nothing else may escape."""
    text = HEADER_LINE + "\r" + ",".join(
        [cid(1), "101", "First1", "Last1", "m1@roster.invalid", "Chicago", "Khadim", "Active", "2026-12-01", "H-1"]
    ) + "\r"
    try:
        parsed = parse_salesforce_csv(raw_bytes(text))
    except ValueError:
        return
    assert isinstance(parsed, ParsedImport)
    for row in parsed.rows:
        assert "\r" not in row.first_name and "\r" not in (row.halqa or "")


def test_cp1252_bytes_use_the_fallback_decoder():
    rows = [member_row(1, first="René", last="O’Hara", halqa="«A»")]
    data = csv_bytes(rows, encoding="cp1252")
    with pytest.raises(UnicodeDecodeError):  # proves the cp1252 branch is the one under test
        data.decode("utf-8")
    parsed = parse_salesforce_csv(data)
    row = parsed.rows[0]
    assert (row.first_name, row.last_name, row.halqa) == ("René", "O’Hara", "«A»")


async def test_cp1252_bytes_reach_the_database_intact(db, org):
    data = csv_bytes([member_row(1, first="René", last="O’Hara")], encoding="cp1252")
    report = await apply_parsed(db, org, parse_salesforce_csv(data))
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert (member.first_name, member.last_name) == ("René", "O’Hara")


def test_non_utf8_garbage_is_refused_with_a_plain_value_error():
    with pytest.raises(ValueError) as exc:
        parse_salesforce_csv(b"\xff\xfe\x00garbage")
    assert "Missing required column" in str(exc.value)


@pytest.mark.parametrize(
    "blob",
    [b"\xff\xfe\x00\x01garbage", b"\x80\x81\x82", b"\x00" * 64, bytes(range(256)), b"\xc3\x28\xa0", b"\xed\xa0\x80"],
)
def test_undecodable_bytes_never_raise_anything_but_value_error(blob):
    try:
        parsed = parse_salesforce_csv(blob)
    except ValueError:
        return
    assert isinstance(parsed, ParsedImport)


def test_empty_file_is_a_value_error():
    with pytest.raises(ValueError, match="empty"):
        parse_salesforce_csv(b"")


@pytest.mark.parametrize("blob", [b"\n", b"\r\n\r\n", b"   \n\t\n", b"\xef\xbb\xbf", b"\xef\xbb\xbf\n\n"])
def test_whitespace_only_file_is_the_same_value_error(blob):
    with pytest.raises(ValueError, match="empty"):
        parse_salesforce_csv(blob)


def test_field_larger_than_the_csv_limit_is_a_value_error_that_echoes_nothing():
    data = csv_bytes([member_row(1, first="x" * 200_000, email="leak.me@roster.invalid")])
    with pytest.raises(ValueError) as exc:
        parse_salesforce_csv(data)
    message = str(exc.value)
    assert message.startswith("The file is not valid CSV:")
    assert "x" * 100 not in message
    assert "leak.me@roster.invalid" not in message
    assert cid(1) not in message


# --- header shape -------------------------------------------------------------------------------------------------


def test_header_only_parses_to_nothing():
    parsed = parse_salesforce_csv(csv_bytes([]))
    assert parsed.rows == [] and parsed.rejects == []
    assert len(parsed.file_sha256) == 64


async def test_header_only_full_export_deactivates_everybody_and_deletes_nobody(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    report = await do_import(db, org, [])
    members = {m.sf_contact_id: m for m in await all_members(db, org.id)}
    assert set(members) == {cid(1), cid(2)}
    assert [m.active for m in members.values()] == [False, False]
    assert report.deactivated == 2 and report.purged == 0 and report.created == 0


def test_every_missing_required_column_is_named():
    for dropped in [f for f in FIELD_ORDER if f != "halqa"]:
        headers = [f for f in FIELD_ORDER if f != dropped]
        with pytest.raises(ValueError, match="Missing required column") as exc:
            parse_salesforce_csv(csv_bytes([member_row(1)], headers=headers))
        assert MEMBER_CSV_COLUMNS[dropped] in str(exc.value)


def test_the_optional_halqa_column_may_be_absent():
    headers = [f for f in FIELD_ORDER if f != "halqa"]
    parsed = parse_salesforce_csv(csv_bytes([member_row(1, halqa="H-1")], headers=headers))
    assert len(parsed.rows) == 1 and parsed.rejects == []
    assert parsed.rows[0].halqa is None  # the column is gone, so its value is gone with it


async def test_extra_columns_are_ignored(db, org):
    headers = [*FIELD_ORDER, "notes", "internal_flag"]
    rows = [{**member_row(1), "notes": "surplus", "internal_flag": "yes"}]
    parsed = parse_salesforce_csv(csv_bytes(rows, headers=headers))
    assert len(parsed.rows) == 1 and parsed.rejects == []
    assert parsed.rows[0].first_name == "First1"
    report = await apply_parsed(db, org, parsed)
    assert report.created == 1 and report.rejects == []


def test_a_renamed_column_is_a_missing_column_not_a_silent_default():
    labels = [MEMBER_CSV_COLUMNS[f] for f in FIELD_ORDER]
    labels[labels.index("email")] = "email_address"
    text = ",".join(labels) + "\n" + ",".join(
        [cid(1), "101", "First1", "Last1", "m1@roster.invalid", "Chicago", "Khadim", "Active", "2026-12-01", ""]
    ) + "\n"
    with pytest.raises(ValueError) as exc:
        parse_salesforce_csv(raw_bytes(text))
    assert str(exc.value) == "Missing required column(s): email"


async def test_reordered_columns_are_mapped_by_name(db, org):
    order = ["majlis", "sf_contact_id", "sf_email", "tanzeem", "amc_id",
             "last_name", "halqa", "first_name", "sf_status", "sf_last_modified"]
    assert sorted(order) == sorted(FIELD_ORDER)
    parsed = parse_salesforce_csv(csv_bytes([member_row(1, majlis="Dallas", halqa="H-1")], headers=order))
    row = parsed.rows[0]
    assert (row.sf_contact_id, row.amc_id, row.majlis, row.halqa) == (cid(1), "101", "Dallas", "H-1")
    assert (row.first_name, row.last_name, row.sf_email, row.tanzeem, row.sf_status) == (
        "First1", "Last1", "m1@roster.invalid", "khuddam", "Active",
    )
    report = await apply_parsed(db, org, parsed)
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert (member.majlis, member.region) == ("Dallas", "Gulf")


def test_header_case_and_padding_are_ignored():
    text = "  CONTACT_ID , Amc_Id ,FIRST_name, Last_Name , Email,MAJLIS , Tanzeem,Status , Last_Modified, Halqa \n"
    text += f"{cid(1)},101,First1,Last1,m1@roster.invalid,Chicago,Khadim,Active,2026-12-01,H-1\n"
    parsed = parse_salesforce_csv(raw_bytes(text))
    assert len(parsed.rows) == 1 and parsed.rejects == []
    assert parsed.rows[0].halqa == "H-1"


# --- row shape ----------------------------------------------------------------------------------------------------


def test_trailing_empty_cells_are_trimmed_but_extra_content_is_malformed():
    base = f"{cid(1)},101,First1,Last1,m1@roster.invalid,Chicago,Khadim,Active,2026-12-01,H-1"
    parsed = parse_salesforce_csv(raw_bytes(HEADER_LINE + "\n" + base + ",,,\n"))
    assert len(parsed.rows) == 1 and parsed.rejects == []

    parsed = parse_salesforce_csv(raw_bytes(HEADER_LINE + "\n" + base + ",surplus\n"))
    assert parsed.rows == []
    assert parsed.rejects == [{"line": 2, "contact_id": cid(1), "reason": "malformed_row"}]


async def test_blank_lines_short_rows_and_missing_contact_ids_are_per_row_rejects(db, org):
    lines = [
        HEADER_LINE,
        "",
        "   ",
        ",,,,,,,,,",
        f"{cid(1)},101,First1,Last1,m1@roster.invalid,Chicago,Khadim,Active,2026-12-01,H-1",
        f"{cid(2)},102,Short",
        ",103,NoContact,c@roster.invalid,Chicago,Khadim,Active,2026-12-01,",
        "   ,104,Blank,Contact,b@roster.invalid,Chicago,Khadim,Active,2026-12-01,",
    ]
    parsed = parse_salesforce_csv(raw_bytes("\n".join(lines) + "\n"))
    # blank and all-comma lines are dropped; a SHORT row (it ends before a required column) is rejected, never read
    # as an inactive member
    assert [r.sf_contact_id for r in parsed.rows] == [cid(1)]
    assert [(r["line"], r["contact_id"], r["reason"]) for r in parsed.rejects] == [
        (6, cid(2), "malformed_row"),
        (7, None, "missing_contact_id"),
        (8, None, "missing_contact_id"),
    ]
    # rejects come back line-sorted
    report = await apply_parsed(db, org, parsed)
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(1)]
    assert [(r["line"], r["contact_id"], r["reason"]) for r in report.rejects] == [
        (6, cid(2), "malformed_row"),
        (7, None, "missing_contact_id"),
        (8, None, "missing_contact_id"),
    ]


async def test_quoted_fields_holding_commas_newlines_and_quotes(db, org):
    rows = [member_row(1, first="Smith, Jr.", last="Line1\nLine2", halqa='Halqa "A"')]
    parsed = parse_salesforce_csv(csv_bytes(rows))
    row = parsed.rows[0]
    assert (row.first_name, row.last_name, row.halqa) == ("Smith, Jr.", "Line1\nLine2", 'Halqa "A"')
    report = await apply_parsed(db, org, parsed)
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert member.last_name == "Line1\nLine2" and member.first_name == "Smith, Jr."


async def test_very_long_fields_are_stored_verbatim(db, org):
    long_first, long_last, long_halqa = "F" * 50_000, "L" * 50_000, "H" * 20_000
    report = await do_import(db, org, [member_row(1, first=long_first, last=long_last, halqa=long_halqa)])
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert member.first_name == long_first and len(member.first_name) == 50_000
    assert member.last_name == long_last and member.halqa == long_halqa


@pytest.mark.parametrize("value", ["日本語", "مرحبا", "😀", "a\rb", "tab\there", "\u200bzwsp", "  padded  "])
async def test_unicode_and_layout_characters_survive_the_round_trip(db, org, value):
    report = await do_import(db, org, [member_row(1, first=value)])
    assert report.created == 1 and report.rejects == []
    assert (await all_members(db, org.id))[0].first_name == value.strip()


async def test_an_embedded_nul_byte_rejects_only_that_row(db, org):
    """PostgreSQL cannot store NUL in text, so the row is rejected (SQLite would accept it and hide the failure)."""
    report = await do_import(db, org, [member_row(1, first="before\x00after"), member_row(2)])
    assert report.created == 1
    assert [(r["contact_id"], r["reason"]) for r in report.rejects] == [(cid(1), "invalid_characters")]
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(2)]


async def test_a_timestamp_that_overflows_utc_is_treated_as_invalid_not_a_crash(db, org):
    parsed = parse_salesforce_csv(csv_bytes([member_row(1, modified="0001-01-01T00:00:00+01:00")]))
    assert len(parsed.rows) == 1 and parsed.rows[0].sf_last_modified is None


async def test_an_unterminated_quote_is_refused_instead_of_swallowing_later_rows():
    text = HEADER_LINE + "\n" + ",".join(
        [cid(1), "101", '"First1', "Last1", "m1@roster.invalid", "Chicago", "Khadim", "Active", "2026-12-01", ""]
    ) + "\n" + ",".join(
        [cid(2), "102", "First2", "Last2", "m2@roster.invalid", "Chicago", "Khadim", "Active", "2026-12-01", ""]
    ) + "\n"
    with pytest.raises(ValueError):
        parse_salesforce_csv(raw_bytes(text))


async def test_a_record_that_ends_before_a_required_column_is_rejected_not_read_as_inactive(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    text = HEADER_LINE + "\n" + ",".join([cid(1), "101", "First1", "Last1", "m1@roster.invalid", "Chicago", "Khadim"]) + "\n"
    parsed = parse_salesforce_csv(raw_bytes(text))
    assert parsed.rows == [] and [(r["contact_id"], r["reason"]) for r in parsed.rejects] == [(cid(1), "malformed_row")]
    report = await apply_parsed(db, org, parsed, partial=True)
    assert report.deactivated == 0
    assert all(m.active for m in await all_members(db, org.id))


async def test_a_duplicated_contact_cannot_hand_its_amc_id_to_a_third_contact(db, org):
    """A/100, A/100, B/100: the file gave AMC 100 to two contacts, so nobody gets it."""
    report = await do_import(
        db, org, [member_row(1, amc="900"), member_row(1, amc="900"), member_row(2, amc="900"), member_row(3)]
    )
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(3)]
    assert {r["contact_id"] for r in report.rejects} == {cid(1), cid(2)}


async def test_a_rejected_contact_is_not_purged(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    old = (await db.execute(select(MkaMember).where(MkaMember.sf_contact_id == cid(2)))).scalars().one()
    old.active = False
    old.updated_at = utcnow() - timedelta(days=800)
    await db.commit()
    report = await do_import(db, org, [member_row(1), member_row(2, majlis="Atlantis")], partial=True)
    assert report.purged == 0 and [r["reason"] for r in report.rejects] == ["unknown_majlis"]
    assert {m.sf_contact_id for m in await all_members(db, org.id)} == {cid(1), cid(2)}


# --- values -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("tanzeem", ["Khadim", "khadim", " KHADIM ", "Khuddam", "khuddam", "\tKhuddam\n", "kHuDdAm"])
async def test_khadim_spellings_are_all_kept(db, org, tanzeem):
    report = await do_import(db, org, [member_row(1, tanzeem=tanzeem)])
    assert report.created == 1 and report.skipped_non_khadim == 0 and report.rejects == []
    assert (await all_members(db, org.id))[0].tanzeem in KHADIM_TANZEEM_VALUES


@pytest.mark.parametrize("tanzeem", ["Tifl", "tifl", " TIFL ", "Ansar", "Atfal", "Khuddams", "Khad", "khuddam-1"])
async def test_non_khadim_tanzeem_is_skipped_and_never_stored(db, org, tanzeem):
    report = await do_import(db, org, [member_row(1), member_row(2, tanzeem=tanzeem)])
    assert report.skipped_non_khadim == 1 and report.rejects == []
    members = await all_members(db, org.id)
    assert [m.sf_contact_id for m in members] == [cid(1)]
    assert all(m.tanzeem in KHADIM_TANZEEM_VALUES for m in members)


@pytest.mark.parametrize("tanzeem", ["", "   ", "\t"])
async def test_blank_tanzeem_is_rejected_and_protects_the_existing_member(db, org, tanzeem):
    await do_import(db, org, [member_row(1)])
    report = await do_import(db, org, [member_row(1, tanzeem=tanzeem)], partial=True)
    assert [r["reason"] for r in report.rejects] == ["missing_tanzeem"]
    assert report.deactivated == 0
    assert {m.sf_contact_id: m.active for m in await all_members(db, org.id)} == {cid(1): True}


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Active", True), ("active", True), (" ACTIVE ", True), ("aCtIvE", True), ("Active\n", True),
        ("Inactive", False), ("inactive", False), ("", False), ("  ", False), ("Act ive", False),
        ("Deceased", False), ("Actif", False),
    ],
)
async def test_status_case_and_whitespace_decide_active(db, org, status, expected):
    report = await do_import(db, org, [member_row(1, status=status)])
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert member.active is expected
    assert member.sf_status == status.strip()


@pytest.mark.parametrize("amc", ["١٢٣", "１２３", "1e3", "0x10", "1_000", "12 34", "-5", "+5", "abc"])
async def test_non_ascii_or_non_digit_amc_ids_are_rejected(db, org, amc):
    report = await do_import(db, org, [member_row(1, amc=amc), member_row(2)])
    assert [r["reason"] for r in report.rejects] == ["invalid_amc_id"]
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(2)]


@pytest.mark.parametrize(
    "value",
    [
        "=cmd|'/C calc'!A0",
        '=HYPERLINK("http://evil.invalid","click")',
        "+1",
        "-1+1",
        "@SUM(A1:A9)",
        "=1+1",
        "\t=cmd",
    ],
)
async def test_formula_injection_values_are_stored_as_plain_text(db, org, value):
    report = await do_import(db, org, [member_row(1, first=value, last=value, halqa=value, email=value)])
    assert report.created == 1 and report.rejects == []
    member = (await all_members(db, org.id))[0]
    assert member.first_name == value.strip()
    assert member.last_name == value.strip()
    assert member.halqa == value.strip()
    assert member.sf_email == value.strip().lower()
    assert member.first_name[0] in "=+-@"  # nothing was escaped, prefixed or defanged


async def test_a_leading_space_before_a_formula_is_stripped_not_preserved(db, org):
    report = await do_import(db, org, [member_row(1, first=" @SUM(A1)")])
    assert report.created == 1
    assert (await all_members(db, org.id))[0].first_name == "@SUM(A1)"


# --- duplicates ---------------------------------------------------------------------------------------------------


async def test_duplicate_contact_id_in_one_file_rejects_both_rows(db, org):
    report = await do_import(db, org, [member_row(1, amc="901"), member_row(1, amc="902"), member_row(2)])
    assert sorted(r["contact_id"] for r in report.rejects) == [cid(1), cid(1)]
    assert {r["reason"] for r in report.rejects} == {"duplicate_contact_in_file"}
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(2)]


async def test_duplicate_contact_id_never_deactivates_the_member_it_names(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    report = await do_import(db, org, [member_row(1), member_row(1), member_row(2)])
    assert report.deactivated == 0
    assert {m.sf_contact_id: m.active for m in await all_members(db, org.id)} == {cid(1): True, cid(2): True}


async def test_duplicate_amc_id_in_one_file_rejects_both_rows(db, org):
    report = await do_import(db, org, [member_row(1, amc="900"), member_row(2, amc="900"), member_row(3)])
    assert sorted(r["contact_id"] for r in report.rejects) == [cid(1), cid(2)]
    assert {r["reason"] for r in report.rejects} == {"duplicate_amc_in_file"}
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(3)]


async def test_amc_ids_differing_only_by_padding_are_still_duplicates(db, org):
    report = await do_import(db, org, [member_row(1, amc=" 900 "), member_row(2, amc="900"), member_row(3)])
    assert {r["reason"] for r in report.rejects} == {"duplicate_amc_in_file"}
    assert [m.sf_contact_id for m in await all_members(db, org.id)] == [cid(3)]


# --- dry run, idempotency, deactivation ---------------------------------------------------------------------------


async def test_dry_run_writes_no_roster_rows(db, org):
    report = await do_import(db, org, [member_row(1), member_row(2)], apply=False)
    assert await all_members(db, org.id) == []
    assert report.dry_run is True and report.created == 2 and report.automatch is None
    imports = await all_imports(db)
    assert len(imports) == 1 and imports[0].dry_run is True
    assert imports[0].counts["created"] == 2


async def test_dry_run_reports_a_deactivation_it_does_not_perform(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    before = snapshot(await all_members(db, org.id))
    report = await do_import(db, org, [member_row(1)], apply=False)  # member 2 is absent from the file
    assert report.dry_run is True and report.deactivated == 1
    assert snapshot(await all_members(db, org.id)) == before
    assert all(m.active for m in await all_members(db, org.id))
    assert len(await all_imports(db)) == 2


async def test_dry_run_does_not_move_amc_ids_between_contacts(db, org):
    await do_import(db, org, [member_row(1, amc="101"), member_row(2, amc="102")])
    before = {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)}
    report = await do_import(db, org, [member_row(1, amc="102"), member_row(2, amc="101")], apply=False)
    assert report.dry_run is True and report.updated == 2
    assert {m.sf_contact_id: m.amc_id for m in await all_members(db, org.id)} == before


async def test_reimport_of_the_same_file_is_idempotent(db, org):
    rows = [member_row(1), member_row(2, majlis="Dallas"), member_row(3, halqa="H-3")]
    await do_import(db, org, rows)
    baseline = snapshot(await all_members(db, org.id))
    for expected_imports in (2, 3):
        report = await do_import(db, org, rows)
        assert report.created == 0 and report.updated == 0 and report.unchanged == 3
        assert report.deactivated == 0 and report.purged == 0 and report.rejects == []
        assert snapshot(await all_members(db, org.id)) == baseline
        assert len(await all_imports(db)) == expected_imports


async def test_a_member_absent_from_a_full_export_becomes_inactive_not_deleted(db, org):
    await do_import(db, org, [member_row(1), member_row(2), member_row(3)])
    ids_before = {m.sf_contact_id: m.id for m in await all_members(db, org.id)}
    report = await do_import(db, org, [member_row(1)])
    members = {m.sf_contact_id: m for m in await all_members(db, org.id)}
    assert set(members) == set(ids_before)
    assert {k: m.id for k, m in members.items()} == ids_before
    assert members[cid(1)].active is True
    assert members[cid(2)].active is False and members[cid(3)].active is False
    assert report.deactivated == 2 and report.purged == 0


async def test_a_deactivated_member_coming_back_is_reactivated_not_duplicated(db, org):
    await do_import(db, org, [member_row(1), member_row(2)])
    await do_import(db, org, [member_row(1)])
    ids = {m.sf_contact_id: m.id for m in await all_members(db, org.id)}
    report = await do_import(db, org, [member_row(1), member_row(2)])
    members = {m.sf_contact_id: m for m in await all_members(db, org.id)}
    assert {k: m.id for k, m in members.items()} == ids
    assert all(m.active for m in members.values())
    assert report.created == 0 and report.deactivated == 0
