"""MKA fork: Salesforce member import (parse, majlis aliases, two-phase upsert, dry-run report)."""

import csv
import io
from datetime import timedelta

import pytest
from sqlmodel import select

from src.db.mka_member import MkaMember, MkaMemberImport, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.services.mka.members_import import (
    MEMBER_CSV_COLUMNS,
    ParsedImport,
    parse_salesforce_csv,
    run_import,
)
from src.services.users.mka_profile import MAJLIS_ALIASES, MAJLIS_TO_REGION, canonical_majlis

H = MEMBER_CSV_COLUMNS


def cid(n: int) -> str:
    return f"003{n:015d}"


def make_csv(rows: list[dict], *, headers: list[str] | None = None) -> bytes:
    """rows use our field names; written under the Salesforce headers."""
    fields = headers or list(H)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([H[f] for f in fields])
    for r in rows:
        w.writerow([r.get(f, "") for f in fields])
    return buf.getvalue().encode("utf-8")


def row(n: int, amc: str | None = None, majlis: str = "Chicago", **kw) -> dict:
    base = {
        "sf_contact_id": cid(n),
        "amc_id": amc if amc is not None else str(100 + n),
        "first_name": f"First{n}",
        "last_name": f"Last{n}",
        "sf_email": f"m{n}@example.invalid",
        "majlis": majlis,
        "tanzeem": "Khuddam",
        "sf_status": "Active",
        "sf_last_modified": "2026-12-01",
        "halqa": "",
    }
    base.update(kw)
    return base


async def do_import(db, org, rows, **kw):
    parsed = parse_salesforce_csv(make_csv(rows))
    kw.setdefault("apply", True)
    kw.setdefault("partial", False)
    kw.setdefault("actor_user_id", 1)
    return await run_import(db, org.id, parsed, **kw)


async def members(db, org):
    return (await db.execute(select(MkaMember).where(MkaMember.org_id == org.id))).scalars().all()


def test_canonical_majlis_aliases():
    expected = {
        "Buffalo": "Rochester", "San Diego": "Los Angeles", "Fitchburg": "Boston",
        "Binghamton": "Syracuse-Binghamton", "Pittsburgh": "Cleveland", "Lehigh Valley": "Philadelphia",
        "Iowa": "Minnesota", "Merced": "Silicon Valley", "New Orleans": "Houston",
        "Middletown": "North Jersey", "Toledo": "Detroit", "Denver": "Tulsa",
    }
    assert MAJLIS_ALIASES == expected
    for alias, target in expected.items():
        assert target in MAJLIS_TO_REGION
        assert canonical_majlis(alias) == target
    assert canonical_majlis("buffalo") == "Rochester"
    assert canonical_majlis("  chicago ") == "Chicago"
    assert canonical_majlis("Atlantis") is None
    assert canonical_majlis("") is None


async def test_import_dry_run_writes_nothing(db, org):
    report = await do_import(db, org, [row(1), row(2, majlis="Dallas")], apply=False)
    assert await members(db, org) == []
    assert report.dry_run is True
    assert report.created == 2
    assert report.by_region == {"Midwest": 1, "Gulf": 1}
    assert report.by_majlis == {"Chicago": 1, "Dallas": 1}
    assert report.automatch is None
    imports = (await db.execute(select(MkaMemberImport))).scalars().all()
    assert len(imports) == 1 and imports[0].dry_run is True


async def test_import_apply_writes_members_and_import_row(db, org):
    report = await do_import(db, org, [row(1), row(2, majlis="buffalo")])
    got = {m.sf_contact_id: m for m in await members(db, org)}
    assert set(got) == {cid(1), cid(2)}
    m2 = got[cid(2)]
    assert (m2.majlis, m2.region, m2.active) == ("Rochester", "Northeast", True)
    assert m2.amc_id == "102" and m2.tanzeem == "khuddam" and m2.last_import_id == report.import_id
    imp = await db.get(MkaMemberImport, report.import_id)
    assert imp.dry_run is False and imp.counts["created"] == 2 and len(imp.file_sha256) == 64


async def test_import_skips_non_khadim(db, org):
    report = await do_import(db, org, [row(1), row(2, tanzeem="Tifl")])
    assert [m.sf_contact_id for m in await members(db, org)] == [cid(1)]
    assert report.skipped_non_khadim == 1
    assert report.rejects == []


async def test_import_unknown_majlis_rejected(db, org):
    report = await do_import(db, org, [row(1), row(2, majlis="Atlantis"), row(3)])
    assert [r["contact_id"] for r in report.rejects] == [cid(2)]
    assert report.rejects[0]["reason"] == "unknown_majlis"
    assert {m.sf_contact_id for m in await members(db, org)} == {cid(1), cid(3)}


async def test_import_amc_moves_between_contacts(db, org):
    await do_import(db, org, [row(1, amc="101"), row(2, amc="500")])
    # B takes 101, A moves to 102: phase 1 must clear A's 101 before B writes it
    report = await do_import(db, org, [row(1, amc="102"), row(2, amc="101")])
    got = {m.sf_contact_id: m.amc_id for m in await members(db, org)}
    assert got == {cid(1): "102", cid(2): "101"}
    assert report.rejects == [] and report.updated == 2


async def test_import_amc_swap_between_contacts(db, org):
    await do_import(db, org, [row(1, amc="101"), row(2, amc="102")])
    await do_import(db, org, [row(1, amc="102"), row(2, amc="101")])
    got = {m.sf_contact_id: m.amc_id for m in await members(db, org)}
    assert got == {cid(1): "102", cid(2): "101"}


async def test_import_duplicate_amc_in_file_rejects_both(db, org):
    report = await do_import(db, org, [row(1, amc="900"), row(2, amc="900"), row(3)])
    assert sorted(r["contact_id"] for r in report.rejects) == [cid(1), cid(2)]
    assert {r["reason"] for r in report.rejects} == {"duplicate_amc_in_file"}
    assert [m.sf_contact_id for m in await members(db, org)] == [cid(3)]


async def test_import_amc_held_by_absent_contact_rejects_row(db, org):
    await do_import(db, org, [row(1, amc="101")])
    report = await do_import(db, org, [row(2, amc="101")], partial=True)
    assert [r["reason"] for r in report.rejects] == ["amc_held_by_other_contact"]
    assert [m.sf_contact_id for m in await members(db, org)] == [cid(1)]


async def test_import_full_deactivates_absent(db, org):
    await do_import(db, org, [row(1), row(2)])
    report = await do_import(db, org, [row(1)])
    got = {m.sf_contact_id: m for m in await members(db, org)}
    assert got[cid(1)].active is True and got[cid(2)].active is False
    assert report.deactivated == 1
    # coming back reactivates
    await do_import(db, org, [row(1), row(2)])
    assert all(m.active for m in await members(db, org))


async def test_import_partial_keeps_absent(db, org):
    await do_import(db, org, [row(1), row(2)])
    report = await do_import(db, org, [row(1)], partial=True)
    assert all(m.active for m in await members(db, org))
    assert report.deactivated == 0


async def test_import_inactive_status_or_moved_tanzeem_deactivates(db, org):
    await do_import(db, org, [row(1), row(2), row(3)])
    report = await do_import(
        db, org, [row(1, sf_status="Inactive"), row(2, tanzeem="Ansar"), row(3)], partial=True
    )
    got = {m.sf_contact_id: m.active for m in await members(db, org)}
    assert got == {cid(1): False, cid(2): False, cid(3): True}
    assert report.skipped_non_khadim == 1
    assert report.deactivated == 2


async def test_import_rejected_row_does_not_deactivate_existing(db, org):
    await do_import(db, org, [row(1), row(2)])
    await do_import(db, org, [row(1), row(2, majlis="Atlantis")])
    assert all(m.active for m in await members(db, org))


async def test_import_purges_old_inactive(db, org):
    await do_import(db, org, [row(1), row(2)])
    old = (await db.execute(select(MkaMember).where(MkaMember.sf_contact_id == cid(2)))).scalars().one()
    old.active = False
    old.updated_at = utcnow() - timedelta(days=800)
    await db.commit()
    report = await do_import(db, org, [row(1)], partial=True)
    assert [m.sf_contact_id for m in await members(db, org)] == [cid(1)]
    assert report.purged == 1


async def test_import_messy_csv(db, org):
    headers = [H[f] for f in H]
    lines = [
        ",".join(f" {h.upper()} " for h in headers),  # header case and padding differ
        "",
        f" {cid(1)} , 0101 ,\"Smith, Jr.\", Lee ,A@Example.INVALID, CHICAGO ,khadim, active ,12/01/2026,",
        "   ,,,,,,,,,",
        f"{cid(2)},abc12,Bad,Amc,b@example.invalid,Chicago,Khadim,Active,2026-12-01,",  # bad AMC
        ",103,No,Contact,c@example.invalid,Chicago,Khadim,Active,2026-12-01,",  # no contact id
        f"{cid(3)},104,Short,Row,d@example.invalid,Dallas",  # short row: tanzeem/status missing
        f"{cid(4)},105,Extra,Cols,e@example.invalid,Dallas,Khadim,Active,2026-12-01,,surplus",  # too many fields
        f"{cid(5)},106,Ok,Row,,Dallas,Khadim,Active,not-a-date,",
    ]
    data = ("\ufeff" + "\r\n".join(lines) + "\r\n").encode("utf-8")
    parsed = parse_salesforce_csv(data)
    assert isinstance(parsed, ParsedImport)
    report = await run_import(db, org.id, parsed, apply=True, partial=False, actor_user_id=1)
    got = {m.sf_contact_id: m for m in await members(db, org)}
    assert set(got) == {cid(1), cid(5)}
    m1 = got[cid(1)]
    assert (m1.amc_id, m1.first_name, m1.last_name, m1.majlis) == ("0101", "Smith, Jr.", "Lee", "Chicago")
    assert m1.sf_email == "a@example.invalid" and m1.sf_last_modified is not None
    assert got[cid(5)].sf_email is None and got[cid(5)].sf_last_modified is None
    reasons = sorted(r["reason"] for r in report.rejects)
    # the short row (ends before a required column) and the over-long row are both malformed
    assert reasons == ["invalid_amc_id", "malformed_row", "malformed_row", "missing_contact_id"]
    assert report.skipped_non_khadim == 0


async def test_blank_tanzeem_rejected_and_keeps_member_active(db, org):
    await do_import(db, org, [row(1), row(2)])
    report = await do_import(db, org, [row(1), row(2, tanzeem="  ")])
    assert [r["reason"] for r in report.rejects] == ["missing_tanzeem"]
    assert report.deactivated == 0 and all(m.active for m in await members(db, org))


async def test_tanzeem_spellings_accepted(db, org):
    report = await do_import(db, org, [row(1, tanzeem=" KHADIM "), row(2, tanzeem="khuddam")])
    assert report.created == 2 and report.skipped_non_khadim == 0


def test_csv_reader_error_is_value_error():
    with pytest.raises(ValueError, match="not valid CSV"):
        parse_salesforce_csv(make_csv([row(1)]) + b"x," + b"a" * 200_000 + b"\n")  # over csv's field size limit


def test_member_csv_columns_match_format_doc():
    assert list(MEMBER_CSV_COLUMNS.values()) == [
        "contact_id", "amc_id", "first_name", "last_name", "email", "majlis", "tanzeem",
        "status", "last_modified", "halqa",
    ]


def test_parse_requires_headers():
    with pytest.raises(ValueError, match="Missing required column"):
        parse_salesforce_csv(b"foo,bar\n1,2\n")
    with pytest.raises(ValueError):
        parse_salesforce_csv(b"")


async def test_reimport_updates_linked_profile(db, org, regular_user):
    await do_import(db, org, [row(1, amc="101", majlis="Chicago")])
    m = (await members(db, org))[0]
    m.user_id = regular_user.id
    db.add(MkaUserProfile(user_id=regular_user.id, majlis="Chicago", region="Midwest", amc_id="101"))
    await db.commit()
    report = await do_import(db, org, [row(1, amc="101", majlis="Dallas")])
    assert report.profile_updates == 1
    prof = await db.get(MkaUserProfile, regular_user.id)
    await db.refresh(prof)
    assert (prof.majlis, prof.region) == ("Dallas", "Gulf")


async def test_reimport_syncs_groups_once_per_affected_user(db, org, regular_user, monkeypatch):
    calls = []

    async def fake_sync(_db, user_id):
        calls.append(user_id)

    monkeypatch.setattr("src.services.mka.members_import.sync_member_groups_after_save", fake_sync)
    await do_import(db, org, [row(1, amc="101", majlis="Chicago")])
    m = (await members(db, org))[0]
    m.user_id = regular_user.id
    db.add(MkaUserProfile(user_id=regular_user.id, majlis="Chicago", region="Midwest", amc_id="101"))
    await db.commit()
    uid = regular_user.id
    await do_import(db, org, [row(1, amc="101", majlis="Dallas")])
    assert calls == [uid]


async def test_import_after_unlink_does_not_restore_profile_amc(db, org, regular_user):
    from src.services.mka.member_link import link_member, unlink_member

    await do_import(db, org, [row(1, amc="101", majlis="Chicago")])
    m = (await members(db, org))[0]
    m_id, uid = m.id, regular_user.id
    assert await link_member(db, m_id, uid, "admin", None) is True
    await unlink_member(db, m_id, actor_user_id=uid)
    report = await do_import(db, org, [row(1, amc="101", majlis="Dallas")])
    assert report.profile_updates == 0
    prof = await db.get(MkaUserProfile, uid)
    await db.refresh(prof)
    assert prof.amc_id is None


async def test_reimport_skips_a_provisional_link_without_counting_or_syncing_it(db, org, regular_user, monkeypatch):
    """Round 3, m1: a provisional link takes no roster values (they land at confirmation), so the import must neither
    count it as a profile update nor trigger a group sync for it."""
    calls = []

    async def fake_sync(_db, user_id):
        calls.append(user_id)

    monkeypatch.setattr("src.services.mka.members_import.sync_member_groups_after_save", fake_sync)
    await do_import(db, org, [row(1, amc="101", majlis="Chicago")])
    m = (await members(db, org))[0]
    m.user_id, m.link_status = regular_user.id, "provisional"
    db.add(MkaUserProfile(user_id=regular_user.id, majlis="Chicago", region="Midwest", amc_id=None))
    await db.commit()
    uid = regular_user.id
    report = await do_import(db, org, [row(1, amc="101", majlis="Dallas")])
    assert report.profile_updates == 0
    assert calls == []
    prof = await db.get(MkaUserProfile, uid)
    await db.refresh(prof)
    assert (prof.majlis, prof.amc_id) == ("Chicago", None)
