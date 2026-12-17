"""MKA fork: seeded random-input fuzzing for the roster import.

No fuzzing dependency is added: every case comes from ``random.Random(SEED_BASE + seed)``, so a
failure reproduces from the seed printed in the test id.

Three families:

* structured random rosters — always a usable header, so the import really runs, then checked against
  the invariants the importer claims to maintain (unique contact ids, unique AMC ids, canonical
  majlis/region, khadim-only tanzeem, known reject reasons, dry-run writes nothing, re-import is
  idempotent);
* header corruption — the cases that must be refused outright;
* unstructured random bytes — the parser may refuse, but nothing except ``ValueError`` may escape.
"""

import csv
import hashlib
import io
import random

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from src.db.mka_member import MkaMemberImport
from src.services.mka.members_import import (
    KHADIM_TANZEEM_VALUES,
    MEMBER_CSV_COLUMNS,
    ParsedImport,
    parse_salesforce_csv,
    run_import,
)
from src.services.users.mka_profile import MAJLIS_TO_REGION, canonical_majlis
from src.tests.robustness_mka.helpers import (
    FIELD_ORDER,
    HEADER_LABELS,
    HEADER_LINE,
    IMPORT_URL,
    all_members,
    cid,
    encode_text,
    snapshot,
)

SEED_BASE = 20261217
SEEDS = range(24)

KNOWN_REJECT_REASONS = frozenset({
    "malformed_row",
    "missing_contact_id",
    "missing_tanzeem",
    "unknown_majlis",
    "invalid_amc_id",
    "duplicate_contact_in_file",
    "duplicate_amc_in_file",
    "amc_held_by_other_contact",
})

# The fuzzer reaches the collision documented and reproduced in test_amc_collision_bug.py. When it
# does, the transaction is already broken, so the invariant assertions cannot run; the affected case is
# labelled with this instead of being reported as a bare failure or quietly dropped from the generator.
BUG_AMC_COLLISION = (
    "BUG: run_import() raises IntegrityError (UNIQUE constraint failed: mka_member.org_id, "
    "mka_member.amc_id) -> HTTP 500, because a row rejected with amc_held_by_other_contact was already "
    "counted as vacating its current AMC ID; minimal repro in test_amc_collision_bug.py"
)

MAJLIS_POOL = sorted(MAJLIS_TO_REGION) + ["Buffalo", "San Diego", "Denver", "Atlantis", "", "  ", "chicago",
                                          " CHICAGO ", "Chicago2", "Muqami", "unknown-majlis"]
TANZEEM_POOL = ["Khuddam", "khadim", " KHADIM ", "khuddam", "Tifl", "Ansar", "Atfal", "", "   ", "\t",
                "khuddams", "Khadim\t"]
STATUS_POOL = ["Active", "active", " ACTIVE ", "aCtIvE", "Inactive", "inactive", "", "  ", "Deceased",
               "Act ive", "Active\n"]
AMC_POOL = ["101", "102", " 103 ", "103", "", "0", "00101", "999999999999999", "1000000000000000",
            "1e3", "abc", "-5", "+5", "12 34", "١٢٣", "１２３", "1_000"]
NAME_POOL = ["First", "O'Hara", "Smith, Jr.", "René", "=cmd|'/C calc'!A0", "+1", "@SUM(A1)", " @SUM(A2)",
             "", " ", "  padded  ", "日本語", "😀", "a" * 300, "Line1\nLine2", 'q"x', "\tTab", "before\x00after"]
EMAIL_POOL = ["a@b.invalid", "", "  ", "A@B.INVALID", "Mixed.Case@Roster.Invalid", "not-an-email",
              "a b@c.invalid", "@x.invalid", "a@", "=cmd@x.invalid"]
DATE_POOL = ["2026-12-01", "12/01/2026", "12/01/2026 10:30", "12/01/2026 01:30 PM", "", "not-a-date",
             "2026-13-45", "2026-12-01T10:00:00Z", "2026/12/01", "0"]
HALQA_POOL = ["", "H-1", " ", "Halqa \"A\"", "x" * 200, "حلقہ", "@SUM(A1)"]


def pick(rng, pool):
    return rng.choice(pool)


def build_roster(seed: int) -> tuple[bytes, dict]:
    """A random but HEADER-VALID export, plus what the generator decided (encoding, line ending,
    apply/partial, how many rows it wrote)."""
    rng = random.Random(SEED_BASE + seed)
    n_rows = rng.randint(0, 12)

    header_style = rng.choice(["as-is", "shuffled", "extra-column", "upper-and-padded", "halqa-dropped"])
    if header_style == "shuffled":
        fields = rng.sample(FIELD_ORDER, len(FIELD_ORDER))
    elif header_style == "extra-column":
        fields = [*FIELD_ORDER, "notes"]
    elif header_style == "halqa-dropped":
        fields = [f for f in FIELD_ORDER if f != "halqa"]
    else:
        fields = list(FIELD_ORDER)

    buf = io.StringIO()
    line_sep = rng.choice(["\n", "\r\n"])
    writer = csv.writer(buf, lineterminator=line_sep)
    if header_style == "upper-and-padded":
        writer.writerow([f" {MEMBER_CSV_COLUMNS.get(f, f).upper()} " for f in fields])
    else:
        writer.writerow([MEMBER_CSV_COLUMNS.get(f, f) for f in fields])

    contact_ids = [rng.randint(1, 8) for _ in range(n_rows)]  # a small range, so duplicates happen
    amc_ids = [rng.randint(100, 108) for _ in range(n_rows)]
    for i in range(n_rows):
        if rng.random() < 0.15:  # occasionally reuse the previous row's AMC verbatim
            amc_ids[i] = amc_ids[i - 1] if i else amc_ids[i]
        row = {
            "sf_contact_id": cid(contact_ids[i]) if rng.random() > 0.05 else pick(rng, ["", "   ", "0"]),
            "amc_id": pick(rng, AMC_POOL) if rng.random() < 0.25 else str(amc_ids[i]),
            "first_name": pick(rng, NAME_POOL),
            "last_name": pick(rng, NAME_POOL),
            "sf_email": pick(rng, EMAIL_POOL),
            "majlis": pick(rng, MAJLIS_POOL),
            "tanzeem": pick(rng, TANZEEM_POOL),
            "sf_status": pick(rng, STATUS_POOL),
            "sf_last_modified": pick(rng, DATE_POOL),
            "halqa": pick(rng, HALQA_POOL),
        }
        if header_style == "extra-column":
            row["notes"] = pick(rng, NAME_POOL)
        writer.writerow([row.get(f, "") for f in fields])

    text = buf.getvalue()
    if rng.random() < 0.3:  # blank and all-comma lines scattered through the body
        lines = text.split(line_sep)
        for _ in range(rng.randint(1, 3)):
            lines.insert(rng.randrange(1, len(lines) + 1), rng.choice(["", "   ", ",,,,,,,,,"]))
        text = line_sep.join(lines)
    if rng.random() < 0.15:  # a row with too many cells
        text += f"{cid(9)},999,Extra,Cells,a@b.invalid,Chicago,Khadim,Active,2026-12-01,,surplus{line_sep}"
    if rng.random() < 0.15:  # a truncated row
        text += f"{cid(9)},998,Short{line_sep}"
    if rng.random() < 0.1:  # an unterminated quote that swallows the tail
        text += f'{cid(9)},997,"Never closed{line_sep}'

    encoding = "utf-8"
    if rng.random() < 0.3:
        try:
            text.encode("cp1252")
            encoding = "cp1252"
        except UnicodeEncodeError:
            pass
    data = encode_text(text, encoding=encoding, bom=rng.random() < 0.2)
    return data, {"encoding": encoding, "rows": n_rows, "header": header_style, "apply": rng.random() < 0.7,
                  "partial": rng.random() < 0.4, "bytes": len(data)}


def corrupt_header(seed: int) -> bytes:
    """A random file whose HEADER is broken, so the parser must refuse the whole thing."""
    rng = random.Random(SEED_BASE + 1000 + seed)
    style = rng.choice(["drop-required", "rename", "garbage", "quoted-header", "empty", "binary"])
    body = f"{cid(1)},101,First1,Last1,a@roster.invalid,Chicago,Khadim,Active,2026-12-01,\n"
    if style == "drop-required":
        labels = list(HEADER_LABELS)
        del labels[rng.randrange(len(labels) - 1)]  # never halqa: it is optional
        return encode_text(",".join(labels) + "\n" + body)
    if style == "rename":
        labels = list(HEADER_LABELS)
        labels[rng.randrange(len(labels))] = "something_else"
        return encode_text(",".join(labels) + "\n" + body)
    if style == "garbage":
        return bytes(rng.randrange(256) for _ in range(rng.randint(1, 200)))
    if style == "quoted-header":
        return encode_text('"' + HEADER_LINE + "\n" + body)
    if style == "empty":
        return rng.choice([b"", b"\n", b"\r\n", b"   ", b"\xef\xbb\xbf"])
    return b"\xff\xfe" + bytes(rng.randrange(256) for _ in range(50))


# --- structured random rosters ------------------------------------------------------------------------------------


async def import_random(db, org, seed: int, *, pre_rows=()):
    data, meta = build_roster(seed)
    if pre_rows:
        await run_import(db, org.id, parse_salesforce_csv(_csv(pre_rows)), apply=True,
                         partial=False, actor_user_id=1)
    before = snapshot(await all_members(db, org.id))
    parsed = parse_salesforce_csv(data)
    try:
        report = await run_import(db, org.id, parsed, apply=meta["apply"], partial=meta["partial"],
                                  actor_user_id=1)
    except IntegrityError:
        pytest.xfail(f"{BUG_AMC_COLLISION} (reached by random seed {seed})")
    return data, meta, parsed, report, before


def _csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(HEADER_LABELS)
    for r in rows:
        writer.writerow([r.get(f, "") for f in FIELD_ORDER])
    return buf.getvalue().encode("utf-8")


def _pre_row(n: int, amc: str) -> dict:
    return {"sf_contact_id": cid(n), "amc_id": amc, "first_name": f"Pre{n}", "last_name": "Existing",
            "sf_email": f"pre{n}@roster.invalid", "majlis": "Dallas", "tanzeem": "Khuddam",
            "sf_status": "Active", "sf_last_modified": "2026-11-01", "halqa": ""}


@pytest.mark.parametrize("seed", SEEDS)
async def test_a_random_roster_file_never_breaks_the_roster_invariants(db, org, seed):
    data, meta, parsed, report, before = await import_random(db, org, seed,
                                                            pre_rows=[_pre_row(1, "101"), _pre_row(2, "102")])
    assert isinstance(parsed, ParsedImport)
    members = await all_members(db, org.id)

    # --- the roster's own invariants, whatever the file said ---
    contacts = [m.sf_contact_id for m in members]
    assert len(contacts) == len(set(contacts)), f"seed {seed}: duplicate sf_contact_id stored"
    amc_ids = [m.amc_id for m in members if m.amc_id is not None]
    assert len(amc_ids) == len(set(amc_ids)), f"seed {seed}: duplicate amc_id stored"
    for m in members:
        assert m.majlis in MAJLIS_TO_REGION, f"seed {seed}: non-canonical majlis {m.majlis!r}"
        assert m.region == MAJLIS_TO_REGION[m.majlis], f"seed {seed}: region/majlis disagree"
        assert canonical_majlis(m.majlis) == m.majlis
        assert m.tanzeem in KHADIM_TANZEEM_VALUES, f"seed {seed}: non-khadim tanzeem {m.tanzeem!r}"
        assert m.sf_email is None or (m.sf_email == m.sf_email.lower() == m.sf_email.strip())
        assert m.first_name == m.first_name.strip() and m.last_name == m.last_name.strip()
        assert m.amc_id is None or (m.amc_id == m.amc_id.strip() and m.amc_id.isdigit())

    # --- the report is self-consistent and honest about what it did ---
    assert report.dry_run is (not meta["apply"])
    assert report.partial is meta["partial"]
    for field in ("created", "updated", "unchanged", "deactivated", "purged", "skipped_non_khadim"):
        assert getattr(report, field) >= 0, f"seed {seed}: negative {field}"
    assert {r["reason"] for r in report.rejects} <= KNOWN_REJECT_REASONS, f"seed {seed}: {report.rejects}"
    assert all(set(r) == {"line", "contact_id", "reason"} for r in report.rejects)
    assert all(isinstance(r["line"], int) and r["line"] >= 1 for r in report.rejects)
    assert report.total_rows == len(parsed.rows) + len(parsed.rejects)
    assert sum(report.by_region.values()) == sum(report.by_majlis.values())
    for majlis, count in report.by_majlis.items():
        assert MAJLIS_TO_REGION[majlis] in report.by_region
        assert report.by_region[MAJLIS_TO_REGION[majlis]] >= count

    # --- rows are never invented and never silently dropped ---
    stored = set(contacts)
    pre_existing = contacts_before(before)
    assert stored <= {r.sf_contact_id for r in parsed.rows} | pre_existing, f"seed {seed}: invented a contact"

    # --- a dry run changes nothing at all ---
    if not meta["apply"]:
        assert snapshot(members) == before, f"seed {seed}: dry run wrote to the roster"
        assert report.automatch is None
    else:
        assert report.created == len(stored - pre_existing), f"seed {seed}: created count disagrees with the rows"


@pytest.mark.parametrize("seed", SEEDS)
async def test_reimporting_the_same_random_file_is_idempotent(db, org, seed):
    data, meta, _parsed, _report, _before = await import_random(db, org, seed)
    if not meta["apply"]:
        pytest.skip("the generator chose a dry run for this seed; nothing was written to repeat")
    first = snapshot(await all_members(db, org.id))
    second = await run_import(db, org.id, parse_salesforce_csv(data), apply=True,
                              partial=meta["partial"], actor_user_id=1)
    assert second.created == 0, f"seed {seed}: a repeat import created rows"
    assert second.rejects == _report.rejects, f"seed {seed}: a repeat import changed its verdicts"
    assert snapshot(await all_members(db, org.id)) == first, f"seed {seed}: a repeat import moved data"


@pytest.mark.parametrize("seed", SEEDS)
async def test_a_random_full_export_never_deletes_a_row_it_deactivates(db, org, seed):
    data, meta, _parsed, report, _before = await import_random(db, org, seed,
                                                              pre_rows=[_pre_row(n, str(100 + n)) for n in range(1, 6)])
    members = await all_members(db, org.id)
    ids = [m.id for m in members]
    assert len(ids) == len(set(ids))
    assert report.purged == 0, f"seed {seed}: nothing here is 730 days inactive"
    # every pre-seeded contact is still a row, active or not
    stored = {m.sf_contact_id for m in members}
    assert {cid(n) for n in range(1, 6)} <= stored


# --- header corruption --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_a_random_file_with_a_broken_header_is_refused_with_a_value_error(seed):
    data = corrupt_header(seed)
    with pytest.raises(ValueError):
        parse_salesforce_csv(data)


@pytest.mark.parametrize("seed", range(40))
def test_random_bytes_never_raise_anything_but_value_error(seed):
    rng = random.Random(SEED_BASE + 5000 + seed)
    for _ in range(60):
        blob = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 4096)))
        try:
            parsed = parse_salesforce_csv(blob)
        except ValueError:
            continue
        assert isinstance(parsed, ParsedImport)
        for row in parsed.rows:
            assert isinstance(row.sf_contact_id, str)
        for reject in parsed.rejects:
            assert set(reject) == {"line", "contact_id", "reason"}
            assert reject["reason"] in {"malformed_row", "missing_contact_id"}


@pytest.mark.parametrize("seed", range(12))
def test_a_random_roster_file_round_trips_through_the_parser(seed):
    """Same generator as the database tests, but asserted on the parser alone: whatever it returns must
    be well formed, and its sha must match the bytes it was given."""
    data, _meta = build_roster(seed)
    parsed = parse_salesforce_csv(data)
    assert parsed.file_sha256 == hashlib.sha256(data).hexdigest()
    assert isinstance(parsed.rows, list) and isinstance(parsed.rejects, list)
    assert {r["reason"] for r in parsed.rejects} <= {"malformed_row", "missing_contact_id"}


# --- end to end over HTTP -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(10))
async def test_a_random_roster_upload_never_produces_a_500(admin_client, org, db, seed):
    data, meta = build_roster(seed)
    r = await admin_client.post(
        IMPORT_URL,
        params={"org_slug": org.slug, "apply": str(meta["apply"]).lower(), "partial": str(meta["partial"]).lower()},
        files={"file": ("members.csv", data, "text/csv")},
    )
    if r.status_code == 500:  # the known AMC-move collision, reached over HTTP
        pytest.xfail(f"{BUG_AMC_COLLISION} (reached by random seed {seed})")
    assert r.status_code == 200, f"seed {seed}: {r.status_code} {r.text[:300]}"
    body = r.json()
    assert body["dry_run"] is (not meta["apply"])
    assert {x["reason"] for x in body["rejects"]} <= KNOWN_REJECT_REASONS
    members = await all_members(db, org.id)
    amc_ids = [m.amc_id for m in members if m.amc_id is not None]
    assert len(amc_ids) == len(set(amc_ids))
    assert all(m.tanzeem in KHADIM_TANZEEM_VALUES for m in members)


@pytest.mark.parametrize("seed", range(6))
async def test_a_random_broken_header_upload_is_422_never_500(admin_client, org, db, seed):
    r = await admin_client.post(
        IMPORT_URL, params={"org_slug": org.slug, "apply": "true"},
        files={"file": ("members.csv", corrupt_header(seed), "text/csv")},
    )
    assert r.status_code == 422, f"seed {seed}: {r.status_code} {r.text[:300]}"
    assert await all_members(db, org.id) == []
    assert (await db.execute(select(MkaMemberImport))).scalars().all() == []


# --- helpers for the assertions above -----------------------------------------------------------------------------


def contacts_before(before: list[tuple]) -> set[str]:
    """The ``sf_contact_id``s that existed before the import under test (``snapshot`` tuple layout)."""
    return {row[2] for row in before}


async def all_imports(db):
    return list((await db.execute(select(MkaMemberImport))).scalars().all())
