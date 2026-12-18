"""MKA fork: helpers for the roster-import / claim-token robustness suite.

Deliberately self-contained: nothing here imports another fork test module, so this package reads
and runs on its own. All data is synthetic (``*.invalid`` addresses, ``003...`` contact ids).
"""

import csv
import io
import json
from datetime import datetime
from typing import Any, Optional

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberImport
from src.db.user_organizations import UserOrganization
from src.db.users import PublicUser, User
from src.security.auth import get_authenticated_user, get_current_user
from src.services.mka import member_claim_token as mct
from src.services.mka.members_import import MEMBER_CSV_COLUMNS, parse_salesforce_csv, run_import

FIELD_ORDER: list[str] = list(MEMBER_CSV_COLUMNS)
HEADER_LABELS: list[str] = list(MEMBER_CSV_COLUMNS.values())

IMPORT_URL = "/api/v1/mka/members/import"
REDEEM_URL = "/api/v1/mka/members/claim/redeem"

CLAIM_SECRET = "robustness-suite-secret-not-a-real-key"


def cid(n: int) -> str:
    """A synthetic Salesforce contact id (the real format is ``003`` + 15 digits)."""
    return f"003{n:015d}"


def member_row(
    n: int,
    *,
    amc: Optional[str] = None,
    majlis: str = "Chicago",
    tanzeem: str = "Khuddam",
    status: str = "Active",
    first: Optional[str] = None,
    last: Optional[str] = None,
    email: Optional[str] = None,
    halqa: str = "",
    modified: str = "2026-12-01",
    contact: Optional[str] = None,
) -> dict[str, Any]:
    """One export row, keyed by our internal field names."""
    return {
        "sf_contact_id": cid(n) if contact is None else contact,
        "amc_id": str(100 + n) if amc is None else amc,
        "first_name": f"First{n}" if first is None else first,
        "last_name": f"Last{n}" if last is None else last,
        "sf_email": f"m{n}@roster.invalid" if email is None else email,
        "majlis": majlis,
        "tanzeem": tanzeem,
        "sf_status": status,
        "sf_last_modified": modified,
        "halqa": halqa,
    }


def encode_text(text: str, *, encoding: str = "utf-8", bom: bool = False) -> bytes:
    if bom:
        encoding = {"utf-8": "utf-8-sig"}.get(encoding, encoding)
    return text.encode(encoding)


def csv_bytes(
    rows: list[dict[str, Any]],
    *,
    headers: Optional[list[str]] = None,
    encoding: str = "utf-8",
    bom: bool = False,
    line_sep: str = "\n",
) -> bytes:
    """Rows written by the stdlib writer (so quoting is correct) under ``headers``.

    ``headers`` takes internal field names; a name that is not one of ours is emitted verbatim, which
    is how the "extra column" cases are built.
    """
    labels = FIELD_ORDER if headers is None else headers
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator=line_sep)
    writer.writerow([MEMBER_CSV_COLUMNS.get(f, f) for f in labels])
    for r in rows:
        writer.writerow([r.get(f, "") for f in labels])
    return encode_text(buf.getvalue(), encoding=encoding, bom=bom)


def raw_bytes(text: str, *, encoding: str = "utf-8", bom: bool = False) -> bytes:
    """A hand-written CSV, byte for byte (malformed quotes, stray NULs, wrong encodings)."""
    return encode_text(text, encoding=encoding, bom=bom)


HEADER_LINE = ",".join(HEADER_LABELS)


def make_client(db, uid: int) -> AsyncClient:
    """An ASGI client signed in as ``uid``. Unhandled errors surface as 500 responses rather than
    propagating, so a test can assert on the status code instead of blowing up.

    ``require_authenticated_user_or_api_token`` is the router-level dependency on ``/mka/members`` and
    it calls ``get_authenticated_user`` as a plain function, so it has to be overridden directly —
    overriding ``get_authenticated_user`` alone leaves the router gate hitting the real resolver.
    """
    from src.router import v1_router
    from src.security.api_token_utils import require_authenticated_user_or_api_token

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    user = PublicUser(
        id=uid, username=f"rob{uid}", first_name="Rob", last_name=str(uid),
        email=f"rob{uid}@roster.invalid", user_uuid=f"user_rob{uid}",
    )
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://robustness.invalid"
    )


# --- roster rows --------------------------------------------------------------------------------------------------


async def mk_member(db, org_id: int, n: int = 1, *, majlis: str = "Dallas", region: str = "Gulf") -> MkaMember:
    m = MkaMember(
        org_id=org_id, sf_contact_id=cid(n), first_name="F", last_name="L",
        majlis=majlis, region=region, tanzeem="khuddam", sf_status="Active", active=True,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def mk_user(db, org_id: int, n: int, *, verified: bool = True, role_id: int = 4, last: str = "L") -> User:
    """``last`` defaults to the roster row's last name (``mk_member``): a claim link needs the names to match (M3)."""
    u = User(
        username=f"rb{n}", first_name="R", last_name=last, email=f"rb{n}@roster.invalid",
        password="x", user_uuid=f"user_rb{n}", email_verified=verified,
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    db.add(
        UserOrganization(
            user_id=u.id, org_id=org_id, role_id=role_id,
            creation_date=str(datetime.now()), update_date=str(datetime.now()),
        )
    )
    await db.commit()
    return u


async def all_members(db, org_id: Optional[int] = None) -> list[MkaMember]:
    stmt = select(MkaMember)
    if org_id is not None:
        stmt = stmt.where(MkaMember.org_id == org_id)
    return list((await db.execute(stmt)).scalars().all())


async def all_imports(db) -> list[MkaMemberImport]:
    return list((await db.execute(select(MkaMemberImport))).scalars().all())


async def all_audits(db, action: Optional[str] = None) -> list[MkaMemberAudit]:
    stmt = select(MkaMemberAudit)
    if action is not None:
        stmt = stmt.where(MkaMemberAudit.action == action)
    return list((await db.execute(stmt)).scalars().all())


async def do_import(db, org, rows, **kw):
    parsed = parse_salesforce_csv(csv_bytes(rows))
    kw.setdefault("apply", True)
    kw.setdefault("partial", False)
    kw.setdefault("actor_user_id", 1)
    return await run_import(db, org.id, parsed, **kw)


def snapshot(members: list[MkaMember]) -> list[tuple]:
    """Everything a re-import must leave alone. ``updated_at`` / ``last_import_id`` are excluded on
    purpose: touching them is how the import records that it saw the row."""
    return sorted(
        (
            m.id, m.org_id, m.sf_contact_id, m.amc_id, m.first_name, m.last_name, m.sf_email,
            m.majlis, m.region, m.halqa, m.tanzeem, m.sf_status, m.sf_last_modified, m.active,
            m.user_id, m.claim_epoch,
        )
        for m in members
    )


def forge_token(jti: str, member_id: int, epoch: int, exp: int, *, secret: str = CLAIM_SECRET) -> str:
    """A signature-VALID token built from the test secret. Needed to reach the signed-expiry and
    epoch checks, which a tampered token can never get to (its signature fails first)."""
    body = mct._b64(json.dumps({"j": jti, "m": member_id, "e": epoch, "x": exp}, separators=(",", ":")).encode())
    sig = mct._b64(mct._sign(secret.encode(), jti, int(member_id), int(epoch), int(exp)))
    return f"{body}.{sig}"
