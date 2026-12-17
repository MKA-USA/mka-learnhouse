"""MKA fork: POST /mka/members/import authorisation (admin session or Full Access org token) and behaviour."""

from datetime import datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.api_tokens import APIToken
from src.db.mka_member import MkaMember
from src.db.organization_config import OrganizationConfig
from src.db.users import PublicUser
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.api_tokens.api_tokens import generate_api_token
from src.tests.services.mka.test_members_import import cid, make_csv, row

URL = "/api/v1/mka/members/import"
RESOURCES = ("courses", "activities", "assignments", "coursechapters", "usergroups", "certifications")


@pytest.fixture(autouse=True)
async def _org_config(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()


def _app(db):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    return app


def session_client(db, uid):
    app = _app(db)
    user = PublicUser(id=uid, username=f"u{uid}", first_name="F", last_name="L", email=f"u{uid}@x.invalid",
                      user_uuid=f"user_{uid}")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def token_client(db, org, *, update: bool):
    full, prefix, hashed = generate_api_token()
    db.add(APIToken(name="prov", token_uuid=f"apitoken_{update}", token_prefix=prefix, token_hash=hashed,
                    org_id=org.id, created_by_user_id=1,
                    rights={r: {"action_read": True, "action_update": update} for r in RESOURCES},
                    creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return AsyncClient(transport=ASGITransport(app=_app(db)), base_url="http://t",
                       headers={"Authorization": f"Bearer {full}"})


def files(rows=None):
    return {"file": ("members.csv", make_csv(rows or [row(1), row(2)]), "text/csv")}


async def count(db):
    return len((await db.execute(select(MkaMember))).scalars().all())


async def test_import_requires_admin_member_403(db, org, regular_user):
    async with session_client(db, regular_user.id) as c:
        r = await c.post(URL, params={"org_slug": org.slug, "apply": "true"}, files=files())
    assert r.status_code == 403
    assert await count(db) == 0


async def test_import_read_only_token_403(db, org):
    async with await token_client(db, org, update=False) as c:
        r = await c.post(URL, params={"org_slug": org.slug, "apply": "true"}, files=files())
    assert r.status_code == 403
    assert await count(db) == 0


async def test_import_token_needs_org_slug(db, org):
    async with await token_client(db, org, update=True) as c:
        r = await c.post(URL, params={"apply": "true"}, files=files())
    assert r.status_code == 422


async def test_import_full_access_token_200(db, org):
    async with await token_client(db, org, update=True) as c:
        r = await c.post(URL, params={"org_slug": org.slug, "apply": "true"}, files=files())
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 2 and r.json()["dry_run"] is False
    assert r.headers["cache-control"] == "private, no-store"
    assert await count(db) == 2


async def test_import_admin_session_dry_run_by_default(db, org, admin_user):
    async with session_client(db, admin_user.id) as c:
        r = await c.post(URL, params={"org_slug": org.slug}, files=files())
        assert r.status_code == 200, r.text
        assert r.json()["dry_run"] is True and r.json()["created"] == 2
        assert await count(db) == 0
        r = await c.post(URL, params={"org_slug": org.slug, "apply": "true"}, files=files())
    assert r.status_code == 200 and await count(db) == 2


async def test_import_bad_file_422(db, org, admin_user):
    async with session_client(db, admin_user.id) as c:
        r = await c.post(URL, params={"org_slug": org.slug},
                         files={"file": ("m.csv", b"foo,bar\n1,2\n", "text/csv")})
    assert r.status_code == 422
