"""MKA fork: the daily cron endpoint for nightly goal snapshots (secret-gated)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.mka_goals import MkaGoalSnapshot
from src.db.mka_member import MkaMember, MkaMemberCourse
from src.tests.routers.mka_compliance_world import add_course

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


async def _seed_org_with_member(db, org):
    await add_course(db, org.id, 1, "course_snap", "Snap", 2, base=100)
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": 1, "department": "Tarbiyyat"}])
    await db.execute(insert(MkaMember), [{
        "org_id": org.id, "sf_contact_id": "003" + "1".zfill(15), "first_name": "F", "last_name": "L",
        "amc_id": "AMC0001", "sf_email": "m1@example.invalid", "majlis": "Dallas", "region": "Gulf",
        "tanzeem": "khuddam", "sf_status": "Active", "active": True, "user_id": None, "claim_epoch": 0,
        "link_status": None, "created_at": datetime(2026, 1, 1), "updated_at": datetime(2026, 1, 1),
    }])
    await db.commit()


async def test_snapshot_is_dated_yesterday(client, db, org):
    await _seed_org_with_member(db, org)
    r = await client.post(RUN + "?dry_run=false", headers={"X-MKA-Cron-Secret": SECRET})
    assert r.status_code == 200
    body = r.json()
    assert body["orgs"] == 1 and body["errors"] == 0 and body["rows"] >= 1
    dates = {row.snapshot_date for row in (await db.execute(select(MkaGoalSnapshot))).scalars().all()}
    assert dates == {(datetime.now(UTC).date() - timedelta(days=1)).isoformat()}


async def test_one_failing_org_does_not_stop_the_others(client, db, org, monkeypatch):
    from src.routers import mka_goal_snapshots as router_mod

    await _seed_org_with_member(db, org)
    bad_org = org.id + 1000
    await db.execute(insert(MkaMemberCourse), [{"org_id": bad_org, "course_id": 2, "department": "Tarbiyyat"}])
    await db.commit()

    real = router_mod.write_snapshots

    async def flaky(session, org_id, day, *, dry_run, with_scores=True):
        if org_id == bad_org:
            raise RuntimeError("boom")
        return await real(session, org_id, day, dry_run=dry_run, with_scores=with_scores)

    monkeypatch.setattr(router_mod, "write_snapshots", flaky)
    r = await client.post(RUN + "?dry_run=false", headers={"X-MKA-Cron-Secret": SECRET})
    assert r.status_code == 500
    body = r.json()
    assert body["errors"] == 1 and body["orgs"] == 2 and body["rows"] >= 1
    rows = (await db.execute(select(MkaGoalSnapshot))).scalars().all()
    assert rows and all(row.org_id == org.id for row in rows)


# --- final review fixes (I5: ?day=) --------------------------------------------------------------------------------


def _iso(days_ago: int) -> str:
    return (datetime.now(UTC).date() - timedelta(days=days_ago)).isoformat()


async def test_explicit_yesterday_stores_scores(client, db, org):
    await _seed_org_with_member(db, org)
    r = await client.post(f"{RUN}?dry_run=false&day={_iso(1)}", headers={"X-MKA-Cron-Secret": SECRET})
    assert r.status_code == 200
    rows = (await db.execute(select(MkaGoalSnapshot))).scalars().all()
    assert rows and {x.snapshot_date for x in rows} == {_iso(1)} and all(x.scores_recorded for x in rows)


async def test_earlier_day_is_a_backfill_without_scores(client, db, org):
    await _seed_org_with_member(db, org)
    r = await client.post(f"{RUN}?dry_run=false&day={_iso(3)}", headers={"X-MKA-Cron-Secret": SECRET})
    assert r.status_code == 200
    rows = (await db.execute(select(MkaGoalSnapshot))).scalars().all()
    assert rows and {x.snapshot_date for x in rows} == {_iso(3)}
    assert all(not x.scores_recorded and x.scored_count == 0 and x.score_sum == 0 and x.passed == {} for x in rows)


@pytest.mark.parametrize("days_ago", [0, -1])
async def test_today_or_future_day_is_422(client, db, org, days_ago):
    r = await client.post(f"{RUN}?dry_run=false&day={_iso(days_ago)}", headers={"X-MKA-Cron-Secret": SECRET})
    assert r.status_code == 422
    assert (await client.post(f"{RUN}?day=not-a-date", headers={"X-MKA-Cron-Secret": SECRET})).status_code == 422
