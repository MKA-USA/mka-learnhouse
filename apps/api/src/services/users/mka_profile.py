"""MKA fork: Majlis / Region profile fields (domain rules).

Single source of truth for the Majlis -> Region mapping and the validation of
the optional profile fields. Pure (no DB); persistence lives further down in
this module's service functions (added in the DB task) and in the router.
"""

import logging
import re
from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_user_profile import MkaUserProfile

MAJLIS_TO_REGION: dict[str, str] = {
    # East
    "Baltimore": "East", "Central Jersey": "East", "Harrisburg": "East",
    "North Jersey": "East", "Philadelphia": "East", "Willingboro": "East",
    # Great Lakes
    "Cleveland": "Great Lakes", "Columbus": "Great Lakes", "Dayton": "Great Lakes",
    "Detroit": "Great Lakes", "Indiana": "Great Lakes", "Kentucky": "Great Lakes",
    # Gulf
    "Austin": "Gulf", "Dallas": "Gulf", "Fort Worth": "Gulf", "Houston": "Gulf",
    "Tulsa": "Gulf",
    # Midwest
    "Chicago": "Midwest", "Kansas City": "Midwest", "Milwaukee": "Midwest",
    "Minnesota": "Midwest", "Oshkosh": "Midwest", "Saint Louis": "Midwest",
    "Zion": "Midwest",
    # Muqami
    "Muqami": "Muqami",
    # New York Metro
    "Bronx": "New York Metro", "Brooklyn": "New York Metro",
    "Long Island": "New York Metro", "Queens": "New York Metro",
    # Northeast
    "Albany": "Northeast", "Boston": "Northeast", "Connecticut": "Northeast",
    "Rochester": "Northeast", "Syracuse-Binghamton": "Northeast",
    # Northwest
    "Bay Point": "Northwest", "Portland": "Northwest", "Sacramento": "Northwest",
    "Seattle": "Northwest", "Silicon Valley": "Northwest",
    # Southeast
    "Atlanta": "Southeast", "Charlotte": "Southeast", "Miami": "Southeast",
    "Orlando": "Southeast", "Tennessee": "Southeast",
    # Southwest
    "Las Vegas": "Southwest", "Los Angeles": "Southwest", "Phoenix": "Southwest",
    "Tucson": "Southwest",
    # Virginia
    "North Virginia": "Virginia", "South Virginia": "Virginia",
    "Richmond": "Virginia", "RTP": "Virginia",
}


# Majalis merged into another one. Salesforce still carries the old names; the roster
# import maps them here and never guesses any other name.
MAJLIS_ALIASES: dict[str, str] = {
    "Buffalo": "Rochester",
    "San Diego": "Los Angeles",
    "Fitchburg": "Boston",
    "Binghamton": "Syracuse-Binghamton",
    "Pittsburgh": "Cleveland",
    "Lehigh Valley": "Philadelphia",
    "Iowa": "Minnesota",
    "Merced": "Silicon Valley",
    "New Orleans": "Houston",
    "Middletown": "North Jersey",
    "Toledo": "Detroit",
    "Denver": "Tulsa",
}


def _majlis_key(name: str) -> str:
    return " ".join(name.split()).casefold()


_MAJLIS_LOOKUP: dict[str, str] = {
    **{_majlis_key(k): k for k in MAJLIS_TO_REGION},
    **{_majlis_key(k): v for k, v in MAJLIS_ALIASES.items()},
}


def canonical_majlis(name: str) -> Optional[str]:
    """Canonical majlis for a Salesforce name (case/whitespace-insensitive; merged majalis via
    ``MAJLIS_ALIASES``), or ``None`` when it is not a known majlis."""
    if not isinstance(name, str):
        return None
    return _MAJLIS_LOOKUP.get(_majlis_key(name))


class Tanzeem(str, Enum):
    KHADIM = "khadim"
    TIFL = "tifl"


_MOBILE_RE = re.compile(r"^(?:\+?1)?([2-9][0-9]{2})([2-9][0-9]{2})([0-9]{4})$")
_AMC_RE = re.compile(r"^[0-9]{1,15}$")  # ASCII digits only (no unicode digits)


def region_for(majlis: str) -> str:
    return MAJLIS_TO_REGION[majlis]


def normalize_mobile(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Enter a valid US mobile number")
    stripped = raw.strip()
    if not stripped:
        return None
    if re.search(r"[A-Za-z]", stripped):
        raise ValueError("Enter a valid US mobile number")
    compact = re.sub(r"[\s().\-]", "", stripped)
    m = _MOBILE_RE.match(compact)
    if not m:
        raise ValueError("Enter a valid US mobile number")
    return "+1" + "".join(m.groups())


def normalize_amc_id(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("AMC ID must contain digits only")
    stripped = raw.strip()
    if not stripped:
        return None
    if not _AMC_RE.match(stripped):
        raise ValueError("AMC ID must contain digits only")
    return stripped


class MkaProfileIn(BaseModel):
    """Client-supplied profile. Unknown keys (e.g. `region`) are ignored."""

    model_config = ConfigDict(extra="ignore")

    majlis: str
    mobile: Optional[str] = None
    amc_id: Optional[str] = None
    tanzeem: Optional[str] = None

    @field_validator("majlis")
    @classmethod
    def _majlis(cls, v: str) -> str:
        v = (v or "").strip()
        if v not in MAJLIS_TO_REGION:
            raise ValueError("Select a valid Majlis")
        return v

    @field_validator("mobile", mode="before")
    @classmethod
    def _mobile(cls, v):
        return normalize_mobile(v)

    @field_validator("amc_id", mode="before")
    @classmethod
    def _amc(cls, v):
        return normalize_amc_id(v)

    @field_validator("tanzeem", mode="before")
    @classmethod
    def _tanzeem(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        try:
            return Tanzeem(str(v).strip().lower()).value
        except ValueError:
            raise ValueError("Tanzeem must be Khadim or Tifl")


def parse_profile(raw: Optional[dict], *, required: bool) -> Optional[MkaProfileIn]:
    """Validate a signup-time profile dict. Raises 422 with per-field messages."""
    if raw is None:
        if required:
            raise HTTPException(
                status_code=422,
                detail=[{"field": "majlis", "message": "Majlis is required", "msg": "Majlis is required"}],
            )
        return None
    try:
        return MkaProfileIn.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=[
                {
                    "field": ".".join(str(p) for p in err["loc"]),
                    "message": err["msg"].removeprefix("Value error, "),
                    # `msg` mirrors `message` so upstream's getErrorMessage (reads
                    # `msg`) shows the real text instead of a generic banner.
                    "msg": err["msg"].removeprefix("Value error, "),
                }
                for err in exc.errors()
            ],
        )


def options_payload() -> dict:
    return {
        "majlis": [
            {"name": name, "region": MAJLIS_TO_REGION[name]}
            for name in sorted(MAJLIS_TO_REGION)
        ],
        "tanzeem": [
            {"value": Tanzeem.KHADIM.value, "label": "Khadim"},
            {"value": Tanzeem.TIFL.value, "label": "Tifl"},
        ],
    }


logger = logging.getLogger(__name__)

_AMC_TAKEN = "That AMC ID is already registered"


async def get_profile(db_session: AsyncSession, user_id: int) -> Optional[MkaUserProfile]:
    stmt = select(MkaUserProfile).where(MkaUserProfile.user_id == user_id)
    return (await db_session.execute(stmt)).scalars().first()


async def profile_status(
    db_session: AsyncSession, user_id: int, *, include_attributes: bool = False
) -> dict:
    """Profile as shown to the user. ``include_attributes`` is ONLY for the GDPR export:
    identity attributes (override, audit...) must never reach the learner-facing routes."""
    row = await get_profile(db_session, user_id)
    if row is None:
        out: dict = {"complete": False}
    else:
        out = {
            "complete": True,
            "majlis": row.majlis,
            "region": row.region,
            "mobile": row.mobile,
            "amc_id": row.amc_id,
            "tanzeem": row.tanzeem,
        }
    if include_attributes:
        from src.services.mka.attributes import export_attributes  # lazy: avoids an import cycle

        attrs = await export_attributes(db_session, user_id)
        if attrs is not None:
            out["mka_attributes"] = attrs
        from src.services.mka.automation_gdpr import export_user_records  # lazy: avoids an import cycle

        records = await export_user_records(db_session, user_id)
        if any(records.values()):  # absent (not empty) when there is nothing: keeps the no-data export shape unchanged
            out["mka_automation"] = records
    return out


async def delete_profile(db_session: AsyncSession, user_id: int) -> None:
    """Delete the user's profile row (GDPR anonymize). Does NOT commit: it must
    run inside the caller's transaction so the scrub is atomic.

    Hard-deleting a user needs no call to this: the FK cascades in the DB.
    """
    from src.services.mka.attributes import delete_attributes  # lazy: avoids an import cycle
    from src.services.mka.automation_gdpr import scrub_user_records  # lazy: avoids an import cycle

    # FIRST: it reads the pending (pre-anonymise) User.email and the attributes row's email_seen, both of which
    # are gone after the statements below / delete_attributes. Covers automation rows AND the expected roster.
    await scrub_user_records(db_session, user_id)
    from src.services.mka.byok import store as byok_store  # lazy, like the two above

    await byok_store.erase_user(db_session, user_id)
    await db_session.execute(
        delete(MkaUserProfile).where(MkaUserProfile.user_id == user_id)  # type: ignore[arg-type]
    )
    await delete_attributes(db_session, user_id)


async def _amc_taken(
    db_session: AsyncSession, amc_id: Optional[str], exclude_user_id: Optional[int]
) -> bool:
    if not amc_id:
        return False
    stmt = select(MkaUserProfile.user_id).where(MkaUserProfile.amc_id == amc_id)
    if exclude_user_id is not None:
        stmt = stmt.where(MkaUserProfile.user_id != exclude_user_id)
    return (await db_session.execute(stmt)).first() is not None


def _locked_field_error(field: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=422, detail=[{"field": field, "message": message, "msg": message}]
    )


async def _linked_member(db_session: AsyncSession, user_id: int, *, for_update: bool = False):
    from src.db.mka_member import MkaMember  # lazy: keeps this module importable without the roster tables

    stmt = select(MkaMember).where(MkaMember.user_id == user_id)  # type: ignore[arg-type]
    if for_update:  # serialize with a concurrent confirmation/unlink until this save commits
        stmt = stmt.with_for_update()
    return (await db_session.execute(stmt)).scalars().first()


async def upsert_profile_with_claim(
    db_session: AsyncSession,
    user_id: int,
    data: MkaProfileIn,
    *,
    actor: Literal["self", "admin", "salesforce"] = "self",
) -> tuple[MkaUserProfile, Optional[str]]:
    """Full-replace upsert of a profile row. Returns ``(row, claim_amc_id)``.

    The roster owns AMC IDs. actor="self" NEVER writes ``amc_id``: the stored value is kept and a differing
    submitted value is returned as ``claim_amc_id`` (a claim request for the linking flow; ``None`` when there
    is nothing to claim). While a roster row is linked to the user, a self save keeps the stored majlis/tanzeem (the
    submitted ones are ignored) and cannot pick Tifl (422); a linked user has no claim to return. actor="admin" may set/change/clear ``amc_id`` (409 if taken);
    actor="salesforce" is the linking routine's writer and behaves like admin without the self locks.
    Default is "self" (safe).
    """
    row = await get_profile(db_session, user_id)
    claim_amc_id: Optional[str] = None
    if actor == "self":
        stored_amc = row.amc_id if row is not None else None
        member = await _linked_member(db_session, user_id, for_update=True)
        # M2: only a CONFIRMED link locks majlis/tanzeem. While the link is provisional the account must be
        # indistinguishable from one with a pending claim (no 422 only the hit would see).
        locked = member is not None and member.link_status != "provisional"
        if data.amc_id is not None and data.amc_id != stored_amc and member is None:
            claim_amc_id = data.amc_id  # an already-linked user has nothing to claim
        if locked:
            if data.tanzeem == Tanzeem.TIFL.value:
                raise _locked_field_error("tanzeem", "Tanzeem comes from Salesforce; contact your Qaid to change it")
            # majlis/tanzeem come from the roster: keep the stored values rather than erroring
            data = data.model_copy(
                update={
                    "majlis": row.majlis if row is not None else member.majlis,
                    "tanzeem": (row.tanzeem if row is not None else None) or Tanzeem.KHADIM.value,
                }
            )
        data = data.model_copy(update={"amc_id": stored_amc})
    if await _amc_taken(db_session, data.amc_id, exclude_user_id=user_id):
        raise HTTPException(status_code=409, detail=_AMC_TAKEN)
    now = str(datetime.now())
    if row is None:
        row = MkaUserProfile(user_id=user_id, created_at=now)
    row.majlis = data.majlis
    row.region = region_for(data.majlis)
    row.mobile = data.mobile
    row.amc_id = data.amc_id
    row.tanzeem = data.tanzeem
    row.updated_at = now
    db_session.add(row)
    try:
        await db_session.commit()
    except IntegrityError:
        await db_session.rollback()
        if await _amc_taken(db_session, data.amc_id, exclude_user_id=user_id):
            raise HTTPException(status_code=409, detail=_AMC_TAKEN)
        raise
    await db_session.refresh(row)
    await sync_member_groups_after_save(db_session, user_id)
    return row, claim_amc_id


async def upsert_profile(
    db_session: AsyncSession,
    user_id: int,
    data: MkaProfileIn,
    *,
    actor: Literal["self", "admin", "salesforce"] = "self",
) -> MkaUserProfile:
    """``upsert_profile_with_claim`` without the claim request (see it for the rules)."""
    row, _claim = await upsert_profile_with_claim(db_session, user_id, data, actor=actor)
    return row


async def sync_member_groups_after_save(db_session: AsyncSession, user_id: int) -> None:
    """Majlis/Region managed groups follow the profile (spec 2026-10-07 section 8). Flag-gated, own session, never
    raises. On signup the org link does not exist yet when the profile is saved, so ``create_user`` calls this again
    after the join (one ``# MKA fork`` line)."""
    try:
        from src.services.mka import identity_sync as _isync  # lazy: avoids an import cycle

        if not _isync.enabled():
            return
        bind = db_session.bind
        await _isync.sync_member_groups(lambda: AsyncSession(bind=bind, expire_on_commit=False), user_id)
    except Exception:  # noqa: BLE001
        logger.exception("MKA member group sync hook failed (ignored)")


async def validate_signup_profile(
    db_session: AsyncSession, raw: Optional[dict], is_oauth: bool
) -> Optional[MkaProfileIn]:
    """Run BEFORE the user row exists. OAuth users may omit it (the gate collects it)."""
    # No AMC-taken check: it was an unauthenticated "is this AMC registered" oracle. ``data.amc_id`` is a claim
    # REQUEST only; ``upsert_profile(actor="self")`` never writes it (the linking flow consumes it).
    return parse_profile(raw, required=not is_oauth)


async def save_signup_profile(
    db_session: AsyncSession, user, data: Optional[MkaProfileIn], org_id: Optional[int] = None, request=None
) -> None:
    """Run right after the user commit.

    The account already exists at this point, so an AMC-ID race (409) must not
    surface as a signup error; the profile gate collects the profile later.
    Any other failure propagates.
    """
    if data is None:
        return
    user_id = user.id  # read before upsert_profile: its rollback() expires `user`
    try:
        _row, claim_amc_id = await upsert_profile_with_claim(db_session, user_id, data)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        # The IntegrityError path rolled back, expiring `user`; the caller keeps
        # using it (org link, UserRead), so reload it before returning.
        await db_session.refresh(user)
        logger.warning(
            "MKA profile not saved at signup (conflict); user %s left to the profile gate",
            user_id,
        )
        return
    if claim_amc_id and org_id is not None:
        # Never raises. The org link does not exist yet, so the org being joined is passed explicitly; without an
        # org (create_user_without_org) the AMC is left unclaimed and the profile gate claims it later.
        from types import SimpleNamespace

        from src.services.mka.member_claim import claim_by_amc  # lazy: avoids an import cycle

        await claim_by_amc(db_session, request, SimpleNamespace(id=user_id), claim_amc_id, "signup_amc", org_id=org_id)
        await db_session.refresh(user)  # the claim commits/rolls back; the caller keeps using `user`
