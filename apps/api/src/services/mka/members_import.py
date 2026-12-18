"""MKA fork: Salesforce member-roster import (CSV).

``parse_salesforce_csv`` turns an exported report into rows plus row-level rejects (no database).
``run_import`` applies it to ``mka_member`` for one org, in one transaction and two phases:

1. clear ``amc_id`` on rows whose AMC ID changes, 2. write the new values. That stops a mid-file collision
   on the ``(org_id, amc_id)`` unique index when an AMC ID moves (or swaps) between contacts.

Rules (spec "Import"):
* the import never guesses a majlis: an unknown one rejects the row (``canonical_majlis`` + aliases only);
* non-Khadim rows are skipped and counted, never stored;
* an AMC ID given to two contacts in one file rejects both rows;
* a full export deactivates members absent from it (never deletes); a partial file deactivates nobody
  except contacts the file itself shows as moved out / inactive;
* a row that was rejected never deactivates the member it names: a typo must not silently drop someone;
* ``dry_run`` (``apply=False``) computes the same report and writes only the ``mka_member_import`` row.
"""

import csv
import hashlib
import io
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberImport, utcnow
from src.services.users.mka_profile import (
    canonical_majlis,
    normalize_amc_id,
    region_for,
    sync_member_groups_after_save,
)

logger = logging.getLogger(__name__)

# our field -> header in the CSV format sent to the Salesforce team. This is the only place that
# changes. Matching ignores case and padding.
MEMBER_CSV_COLUMNS: dict[str, str] = {
    "sf_contact_id": "contact_id",
    "amc_id": "amc_id",
    "first_name": "first_name",
    "last_name": "last_name",
    "sf_email": "email",
    "majlis": "majlis",
    "tanzeem": "tanzeem",
    "sf_status": "status",
    "sf_last_modified": "last_modified",
    "halqa": "halqa",
}
# halqa is optional in the file; every other column must be present.
OPTIONAL_COLUMNS = frozenset({"halqa"})

# Compared lower-cased and trimmed. The format doc's sample value is "Khuddam".
KHADIM_TANZEEM_VALUES = frozenset({"khadim", "khuddam"})
ACTIVE_STATUS_VALUES = frozenset({"active"})

PURGE_AFTER = timedelta(days=730)
MAX_STORED_ERRORS = 500
_DATE_FORMATS = ("%m/%d/%Y %H:%M", "%m/%d/%Y %I:%M %p", "%m/%d/%Y", "%Y/%m/%d")


@dataclass
class MemberRow:
    line: int
    sf_contact_id: str
    amc_id: str
    first_name: str
    last_name: str
    sf_email: Optional[str]
    majlis: str
    tanzeem: str
    sf_status: str
    sf_last_modified: Optional[datetime]
    halqa: Optional[str]


@dataclass
class ParsedImport:
    rows: list[MemberRow]
    rejects: list[dict[str, Any]]
    file_sha256: str


@dataclass
class ImportReport:
    dry_run: bool
    partial: bool
    import_id: Optional[int] = None
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    deactivated: int = 0
    purged: int = 0
    skipped_non_khadim: int = 0
    by_region: dict[str, int] = field(default_factory=dict)
    by_majlis: dict[str, int] = field(default_factory=dict)
    rejects: list[dict[str, Any]] = field(default_factory=list)
    profile_updates: int = 0
    profile_update_failures: int = 0
    automatch: Optional[dict[str, Any]] = None  # filled by the linking task

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _parse_date(raw: str) -> Optional[datetime]:
    raw = raw.strip()
    if not raw:
        return None
    parsed: Optional[datetime] = None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        for fmt in _DATE_FORMATS:
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        try:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        except OverflowError:  # e.g. 0001-01-01T00:00:00+01:00 cannot be expressed in UTC: treat as invalid
            return None
    return parsed


def parse_salesforce_csv(data: bytes) -> ParsedImport:
    """Parse the export. Raises ``ValueError`` when the header row lacks a required column; any other
    problem is a per-row reject (``line``, ``contact_id``, ``reason``). Blank lines are ignored."""
    try:
        return _parse(data)
    except csv.Error as exc:
        raise ValueError(f"The file is not valid CSV: {exc}") from exc


def _parse(data: bytes) -> ParsedImport:
    sha = hashlib.sha256(data).hexdigest()
    reader = csv.reader(io.StringIO(_decode(data), newline=""), strict=True)  # an unterminated quote is a csv.Error
    header: Optional[list[str]] = None
    for first in reader:
        if any(c.strip() for c in first):
            header = [c.strip().casefold() for c in first]
            break
    if header is None:
        raise ValueError("The file is empty")

    index: dict[str, int] = {}
    missing: list[str] = []
    for fld, label in MEMBER_CSV_COLUMNS.items():
        pos = header.index(label.casefold()) if label.casefold() in header else None
        if pos is None:
            if fld not in OPTIONAL_COLUMNS:
                missing.append(label)
        else:
            index[fld] = pos
    if missing:
        raise ValueError("Missing required column(s): " + ", ".join(missing))

    rows: list[MemberRow] = []
    rejects: list[dict[str, Any]] = []
    width = len(header)
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        line = reader.line_num
        while len(cells) > width and not cells[-1].strip():  # trailing commas
            cells.pop()

        def cell(name: str) -> str:
            pos = index.get(name)
            return cells[pos].strip() if pos is not None and pos < len(cells) else ""

        contact = cell("sf_contact_id")
        if len(cells) > width:
            rejects.append({"line": line, "contact_id": contact or None, "reason": "malformed_row"})
            continue
        if not contact:
            rejects.append({"line": line, "contact_id": None, "reason": "missing_contact_id"})
            continue
        if any(pos >= len(cells) for fld, pos in index.items() if fld not in OPTIONAL_COLUMNS):
            # the record ends before a required column: an absent status would read as "inactive"
            rejects.append({"line": line, "contact_id": contact, "reason": "malformed_row"})
            continue
        if any("\x00" in c for c in cells):  # PostgreSQL cannot store NUL in text
            rejects.append({"line": line, "contact_id": contact, "reason": "invalid_characters"})
            continue
        rows.append(
            MemberRow(
                line=line,
                sf_contact_id=contact,
                amc_id=cell("amc_id"),
                first_name=cell("first_name"),
                last_name=cell("last_name"),
                sf_email=cell("sf_email").lower() or None,
                majlis=cell("majlis"),
                tanzeem=cell("tanzeem").casefold(),
                sf_status=cell("sf_status"),
                sf_last_modified=_parse_date(cell("sf_last_modified")),
                halqa=cell("halqa") or None,
            )
        )
    return ParsedImport(rows=rows, rejects=rejects, file_sha256=sha)


@dataclass
class _Candidate:
    row: MemberRow
    majlis: str
    region: str
    amc_id: Optional[str]
    active: bool


def _reject(rejects: list[dict[str, Any]], row: MemberRow, reason: str) -> None:
    rejects.append({"line": row.line, "contact_id": row.sf_contact_id, "reason": reason})


def _fields(c: _Candidate) -> dict[str, Any]:
    r = c.row
    return {
        "amc_id": c.amc_id,
        "first_name": r.first_name,
        "last_name": r.last_name,
        "sf_email": r.sf_email,
        "majlis": c.majlis,
        "region": c.region,
        "halqa": r.halqa,
        "tanzeem": r.tanzeem,
        "sf_status": r.sf_status,
        "sf_last_modified": r.sf_last_modified,
        "active": c.active,
    }


def _profile_applier():
    """Task 3's ``apply_member_to_profile``; None until it exists so this module loads without it."""
    try:
        from src.services.mka.member_link import apply_member_to_profile
    except ModuleNotFoundError as exc:
        if exc.name == "src.services.mka.member_link":
            return None  # Task 3 not built yet
        raise
    return apply_member_to_profile


async def run_import(
    db: AsyncSession,
    org_id: int,
    parsed: ParsedImport,
    *,
    apply: bool,
    partial: bool,
    actor_user_id: Optional[int],
) -> ImportReport:
    now = utcnow()
    report = ImportReport(dry_run=not apply, partial=partial, total_rows=len(parsed.rows) + len(parsed.rejects))
    rejects: list[dict[str, Any]] = list(parsed.rejects)

    existing: dict[str, MkaMember] = {
        m.sf_contact_id: m
        for m in (await db.execute(select(MkaMember).where(MkaMember.org_id == org_id))).scalars().all()
    }

    # --- classify rows -------------------------------------------------------------------------------
    candidates: list[_Candidate] = []
    moved_out: set[str] = set()  # existing contacts the file shows as no longer Khadim
    for r in parsed.rows:
        if not r.tanzeem:
            _reject(rejects, r, "missing_tanzeem")
            continue
        if r.tanzeem not in KHADIM_TANZEEM_VALUES:
            report.skipped_non_khadim += 1
            if r.sf_contact_id in existing:
                moved_out.add(r.sf_contact_id)
            continue
        majlis = canonical_majlis(r.majlis)
        if majlis is None:
            _reject(rejects, r, "unknown_majlis")
            continue
        try:
            amc = normalize_amc_id(r.amc_id)
        except ValueError:
            _reject(rejects, r, "invalid_amc_id")
            continue
        candidates.append(
            _Candidate(r, majlis, region_for(majlis), amc, r.sf_status.strip().casefold() in ACTIVE_STATUS_VALUES)
        )

    def drop_duplicates(items: list[_Candidate], key, reason: str) -> list[_Candidate]:
        seen: dict[str, int] = {}
        for c in items:
            k = key(c)
            if k is not None:
                seen[k] = seen.get(k, 0) + 1
        kept = []
        for c in items:
            k = key(c)
            if k is not None and seen[k] > 1:
                _reject(rejects, c.row, reason)
            else:
                kept.append(c)
        return kept

    # AMC duplicates are counted over DISTINCT contacts BEFORE duplicate contacts are dropped: with A/100, A/100,
    # B/100 the A rows would otherwise vanish first and B would be handed AMC 100 although the file gave it to two.
    contacts_per_amc: dict[str, set[str]] = {}
    for c in candidates:
        if c.amc_id:
            contacts_per_amc.setdefault(c.amc_id, set()).add(c.row.sf_contact_id)
    kept_amc: list[_Candidate] = []
    for c in candidates:
        if c.amc_id and len(contacts_per_amc[c.amc_id]) > 1:
            _reject(rejects, c.row, "duplicate_amc_in_file")
        else:
            kept_amc.append(c)
    candidates = drop_duplicates(kept_amc, lambda c: c.row.sf_contact_id, "duplicate_contact_in_file")

    # An AMC ID still held by a contact this file does not touch cannot move: reject instead of colliding. Rejections
    # are decided BEFORE anything is considered freed: a rejected row keeps the AMC ID it holds (it is "untouched"
    # from then on), which can in turn block another row that wanted that ID, so repeat until nothing changes. Every
    # pass removes at least one candidate, so this ends. Dry run and apply share this code path.
    while True:
        touched = {c.row.sf_contact_id for c in candidates}
        held_by_untouched = {m.amc_id: cid for cid, m in existing.items() if m.amc_id and cid not in touched}
        kept: list[_Candidate] = []
        for c in candidates:
            if c.amc_id and held_by_untouched.get(c.amc_id, c.row.sf_contact_id) != c.row.sf_contact_id:
                _reject(rejects, c.row, "amc_held_by_other_contact")
            else:
                kept.append(c)
        if len(kept) == len(candidates):
            break
        candidates = kept
    candidate_ids = {c.row.sf_contact_id for c in candidates}

    # --- plan ---------------------------------------------------------------------------------------
    protected = {r["contact_id"] for r in rejects if r.get("contact_id")}
    to_create: list[_Candidate] = []
    to_update: list[tuple[MkaMember, _Candidate, dict[str, Any]]] = []
    touch_only: list[MkaMember] = []
    profile_targets: list[int] = []  # member ids of linked members whose amc/majlis changed
    deactivate: list[MkaMember] = []
    for c in candidates:
        m = existing.get(c.row.sf_contact_id)
        if m is None:
            to_create.append(c)
            continue
        new = _fields(c)
        changed = {k: v for k, v in new.items() if getattr(m, k) != v}
        if not changed:
            touch_only.append(m)
            continue
        to_update.append((m, c, changed))
        if m.active and not c.active:
            report.deactivated += 1
        if m.user_id is not None and m.link_status != "provisional" and ({"amc_id", "majlis"} & changed.keys()):  # a provisional link takes the roster values only when confirmed
            profile_targets.append(m.id)
    for cid, m in existing.items():
        if not m.active or cid in candidate_ids or cid in protected:
            continue
        if cid in moved_out or not partial:
            deactivate.append(m)
    report.deactivated += len(deactivate)

    purge = [
        m for cid, m in existing.items()
        if not m.active and m.updated_at < now - PURGE_AFTER and cid not in candidate_ids and cid not in protected
    ]

    report.created = len(to_create)
    report.updated = len(to_update)
    report.unchanged = len(touch_only)
    report.purged = len(purge)
    report.rejects = sorted(rejects, key=lambda r: (r["line"], r["reason"]))
    for c in candidates:
        if c.active:
            report.by_region[c.region] = report.by_region.get(c.region, 0) + 1
            report.by_majlis[c.majlis] = report.by_majlis.get(c.majlis, 0) + 1
    report.profile_updates = len(profile_targets)

    # --- write --------------------------------------------------------------------------------------
    import_row = MkaMemberImport(
        org_id=org_id,
        actor_user_id=actor_user_id,
        file_sha256=parsed.file_sha256,
        dry_run=not apply,
        partial=partial,
    )
    db.add(import_row)
    await db.flush()
    report.import_id = import_row.id

    applier = _profile_applier() if apply and profile_targets else None
    if apply:
        # phase 1: free every AMC ID that is about to change
        for m, _c, changed in to_update:
            if "amc_id" in changed and m.amc_id is not None:
                m.amc_id = None
        await db.flush()
        # phase 2: write new values
        for m, _c, changed in to_update:
            for k, v in changed.items():
                setattr(m, k, v)
            m.last_import_id = import_row.id
            m.updated_at = now
        for m in touch_only:
            m.last_import_id = import_row.id
            m.updated_at = now
        for c in to_create:
            db.add(MkaMember(org_id=org_id, sf_contact_id=c.row.sf_contact_id, last_import_id=import_row.id,
                             created_at=now, updated_at=now, **_fields(c)))
        for m in deactivate:
            m.active = False
            m.updated_at = now
        purged = 0
        for i in range(0, len(purge), 500):
            ids = [m.id for m in purge[i : i + 500]]
            # eligibility is re-checked in the DELETE: a concurrent import may have reactivated the row since the read
            result = await db.execute(
                delete(MkaMember).where(
                    MkaMember.id.in_(ids),
                    MkaMember.active.is_(False),
                    MkaMember.updated_at < now - PURGE_AFTER,
                )
            )
            purged += result.rowcount or 0
        report.purged = purged
        if profile_targets and applier is None:
            logger.warning("apply_member_to_profile unavailable: %d linked profiles not updated", len(profile_targets))
            report.profile_updates = 0
        await db.flush()

    summary = report.to_dict()
    import_row.counts = {k: v for k, v in summary.items() if k != "rejects"}
    import_row.errors = report.rejects[:MAX_STORED_ERRORS]
    await db.commit()

    if applier is not None:
        report.profile_updates = 0
        synced_users: list[int] = []
        for member_id in profile_targets:
            member = await db.get(MkaMember, member_id)
            if member is None or member.user_id is None:
                continue
            user_id = member.user_id
            try:
                await applier(db, member, user_id)
                report.profile_updates += 1
                if user_id not in synced_users:
                    synced_users.append(user_id)
            except Exception:  # one profile must not undo a committed import
                logger.exception("apply_member_to_profile failed for member %s", member_id)
                await db.rollback()
                report.profile_update_failures += 1
        for user_id in synced_users:  # group sync once per affected user (apply_member_to_profile does not sync)
            await sync_member_groups_after_save(db, user_id)
    if apply:
        from src.services.mka.member_claim import automatch  # lazy: member_claim imports the linking stack

        try:
            report.automatch = await automatch(db, org_id)
        except Exception as exc:  # noqa: BLE001 - the import is already committed; never 500 it
            logger.exception("MKA automatch failed after import %s", report.import_id)
            await db.rollback()
            report.automatch = {"error": type(exc).__name__}
    return report
