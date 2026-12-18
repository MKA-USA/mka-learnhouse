"""MKA fork: the daily cron endpoint for the roster audit retention (secret-gated, counts only)."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMemberAudit, utcnow

RUN = "/api/v1/mka/automation/member-retention/run"
SECRET = "s3cret-for-tests-only"


@pytest.fixture
def client(db, monkeypatch):
    from src.router import v1_router

    monkeypatch.setenv("MKA_AUTOMATION_CRON_SECRET", SECRET)
    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_requires_the_cron_secret(client):
    assert (await client.post(RUN)).status_code == 401
    assert (await client.post(RUN, headers={"X-MKA-Cron-Secret": "wrong"})).status_code == 401


async def test_dry_run_default_then_real_purge(client, db, org):
    db.add(MkaMemberAudit(org_id=org.id, action="linked", created_at=utcnow() - timedelta(days=2000)))
    db.add(MkaMemberAudit(org_id=org.id, action="linked", created_at=utcnow()))
    await db.commit()
    headers = {"X-MKA-Cron-Secret": SECRET}
    r = await client.post(RUN, headers=headers)
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["audit"] == 1
    assert (await db.execute(select(func.count()).select_from(MkaMemberAudit))).scalar() == 2
    r = await client.post(RUN, params={"dry_run": "false"}, headers=headers)
    assert r.json()["audit"] == 1 and set(r.json()) == {"dry_run", "retention_days", "audit", "imports", "view_audit", "office_linked_members"}
    assert (await db.execute(select(func.count()).select_from(MkaMemberAudit))).scalar() == 1
