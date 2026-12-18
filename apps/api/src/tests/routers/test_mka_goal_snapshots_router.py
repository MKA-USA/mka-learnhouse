"""MKA fork: the daily cron endpoint for nightly goal snapshots (secret-gated)."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert

from src.core.events.database import get_db_session
from src.db.mka_member import MkaMemberCourse

RUN = "/api/v1/mka/automation/goal-snapshots/run"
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


async def test_good_secret_returns_200_with_counts(client, db, org):
    # Add a member-course row so the org is discovered
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": 999, "department": "Test"}])
    await db.commit()
    headers = {"X-MKA-Cron-Secret": SECRET}
    r = await client.post(RUN, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True
    assert "orgs" in body
    assert "programs" in body
    assert "rows" in body
