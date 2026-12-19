"""MKA fork: POST /mka/compliance/cycles/{id}/office-accounts/provision. Flag off 404, admin session only (no token,
no maintainer, no plain member), dry run by default. Synthetic ``office.test`` data only."""

from datetime import date, datetime

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.api_tokens import APIToken
from src.db.mka_compliance import MkaComplianceCycle, MkaComplianceExpected
from src.db.organization_config import OrganizationConfig
from src.db.users import PublicUser, User
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.api_tokens.api_tokens import generate_api_token
from src.tests.routers.mka_compliance_world import add_user

NOW = str(datetime.now())


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    from src.services.mka import attributes as attrs

    rules = attrs.get_rules()  # the parser must recognise the synthetic domain like mkausa.org
    monkeypatch.setitem(rules.domains, "office.test", rules.domains["mkausa.org"])
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "office.test")
    monkeypatch.setenv("MKA_OFFICE_PROVISION_ENABLED", "true")


@pytest.fixture
async def cycle(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"}, creation_date=NOW, update_date=NOW))
    c = MkaComplianceCycle(org_id=org.id, label="2026-27", starts_on=date(2026, 11, 1), deadline_on=date(2026, 12, 1))
    db.add(c)
    await db.commit()
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=c.id, email="qaid.albany@office.test", level="local",
                                 majlis="Albany", region="Northeast", role_title="Qaid"))
    await add_user(db, org.id, 30, "maint@x.invalid", role_id=2)  # maintainer
    await db.commit()
    return c


def _app(db):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    return app


def client_for(db, uid):
    app = _app(db)
    user = PublicUser(id=uid, username=f"u{uid}", first_name="F", last_name="L", email=f"u{uid}@x.invalid", user_uuid=f"user_{uid}")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def url(c):
    return f"/api/v1/mka/compliance/cycles/{c.id}/office-accounts/provision"


async def post(client, org, c, body=None):
    async with client as cl:
        return await cl.post(url(c), params={"org_id": org.id}, json=body if body is not None else {})


async def test_flag_off_is_404_even_for_an_admin(db, org, cycle, monkeypatch):
    monkeypatch.delenv("MKA_OFFICE_PROVISION_ENABLED")
    r = await post(client_for(db, 1), org, cycle, {"dry_run": False})
    assert r.status_code == 404
    assert (await db.execute(select(func.count()).select_from(User).where(User.email == "qaid.albany@office.test"))).scalar_one() == 0


@pytest.mark.parametrize("uid", [2, 30])  # plain member, maintainer
async def test_non_admin_is_403(db, org, cycle, uid):
    r = await post(client_for(db, uid), org, cycle, {"dry_run": False})
    assert r.status_code == 403
    assert (await db.execute(select(func.count()).select_from(User).where(User.email == "qaid.albany@office.test"))).scalar_one() == 0


async def test_api_token_is_403(db, org, cycle):
    full, prefix, hashed = generate_api_token()
    db.add(APIToken(name="t", token_uuid="apitoken_o", token_prefix=prefix, token_hash=hashed, org_id=org.id, created_by_user_id=1,
                    rights={r: {"action_read": True, "action_update": True} for r in ("courses", "activities", "assignments", "coursechapters", "usergroups", "certifications")},
                    creation_date=NOW, update_date=NOW))
    await db.commit()
    app = _app(db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t", headers={"Authorization": f"Bearer {full}"}) as c:
        r = await c.post(url(cycle), params={"org_slug": org.slug}, json={"dry_run": False})
    assert r.status_code == 403
    assert (await db.execute(select(func.count()).select_from(User).where(User.email == "qaid.albany@office.test"))).scalar_one() == 0


async def test_admin_dry_run_default_then_apply(db, org, cycle):
    r = await post(client_for(db, 1), org, cycle)  # empty body: dry_run defaults to true
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["would_create"] == 1
    assert r.headers["cache-control"] == "private, no-store"
    assert (await db.execute(select(func.count()).select_from(User).where(User.email == "qaid.albany@office.test"))).scalar_one() == 0
    r = await post(client_for(db, 1), org, cycle, {"dry_run": False})
    assert r.status_code == 200 and r.json()["created"] == 1
    assert "qaid.albany" not in r.text  # no addresses in the response
    r = await post(client_for(db, 1), org, cycle, {"dry_run": False})
    assert r.json()["created"] == 0


async def test_empty_google_only_config_is_409(db, org, cycle, monkeypatch):
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "")
    r = await post(client_for(db, 1), org, cycle, {"dry_run": False})
    assert r.status_code == 409


async def test_cross_org_cycle_is_not_found(db, org, other_org, cycle):
    from src.db.user_organizations import UserOrganization

    db.add(UserOrganization(user_id=1, org_id=other_org.id, role_id=1, creation_date=NOW, update_date=NOW))  # admin of BOTH orgs
    await db.commit()
    r = await post(client_for(db, 1), other_org, cycle)  # the cycle belongs to org 1
    assert r.status_code == 404
    assert (await db.execute(select(func.count()).select_from(User).where(User.email == "qaid.albany@office.test"))).scalar_one() == 0


async def test_unknown_body_field_is_422(db, org, cycle):
    r = await post(client_for(db, 1), org, cycle, {"dry_run": False, "org_id": 99})
    assert r.status_code == 422
