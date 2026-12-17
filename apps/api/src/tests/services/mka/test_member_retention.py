"""MKA fork: 3-year retention of the roster audit trail (issue #74). Synthetic data only."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from src.db.mka_member import (
    MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberClaimToken, MkaMemberImport, MkaMemberViewAudit,
)
from src.services.mka import member_retention as ret

NOW = datetime(2026, 12, 17, 12, 0, 0)
OLD = NOW - timedelta(days=1096)
EDGE_NEW = NOW - timedelta(days=1094)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv(ret.ENV_VAR, raising=False)


async def count(db, model) -> int:
    return int((await db.execute(select(func.count()).select_from(model))).scalar())


async def seed(db, org, created):
    db.add(MkaMemberAudit(org_id=org.id, action="linked", reason="x", created_at=created))
    db.add(MkaMemberImport(org_id=org.id, file_sha256="a" * 64, created_at=created))
    db.add(MkaMemberViewAudit(org_id=org.id, action="view_report", scope="all", tier="admin", created_at=created))
    await db.commit()


async def test_rows_older_than_three_years_go_newer_stay(db, org):
    await seed(db, org, OLD)
    await seed(db, org, EDGE_NEW)
    result = await ret.purge_expired(db, now=NOW)
    assert (result["audit"], result["imports"], result["view_audit"]) == (1, 1, 1)
    for model in (MkaMemberAudit, MkaMemberImport, MkaMemberViewAudit):
        (row,) = (await db.execute(select(model))).scalars().all()
        assert row.created_at == EDGE_NEW


async def test_dry_run_counts_without_deleting(db, org):
    await seed(db, org, OLD)
    result = await ret.purge_expired(db, dry_run=True, now=NOW)
    assert (result["audit"], result["imports"], result["view_audit"]) == (1, 1, 1)
    assert await count(db, MkaMemberAudit) == await count(db, MkaMemberImport) == await count(db, MkaMemberViewAudit) == 1


async def test_batches_cover_every_row(db, org):
    for _ in range(7):
        db.add(MkaMemberAudit(org_id=org.id, action="linked", created_at=OLD))
    await db.commit()
    result = await ret.purge_expired(db, now=NOW, batch_size=3)
    assert result["audit"] == 7 and await count(db, MkaMemberAudit) == 0


async def test_env_override_and_clamp(db, org, monkeypatch):
    assert ret.retention_days() == 1095
    monkeypatch.setenv(ret.ENV_VAR, "730")
    assert ret.retention_days() == 730
    monkeypatch.setenv(ret.ENV_VAR, "30")  # below the floor
    assert ret.retention_days() == 365
    monkeypatch.setenv(ret.ENV_VAR, "0")
    assert ret.retention_days() == 365
    monkeypatch.setenv(ret.ENV_VAR, "-5")
    assert ret.retention_days() == 365
    monkeypatch.setenv(ret.ENV_VAR, "banana")
    assert ret.retention_days() == 1095
    monkeypatch.setenv(ret.ENV_VAR, "730")
    db.add(MkaMemberAudit(org_id=org.id, action="linked", created_at=NOW - timedelta(days=800)))
    db.add(MkaMemberAudit(org_id=org.id, action="linked", created_at=NOW - timedelta(days=700)))
    await db.commit()
    assert (await ret.purge_expired(db, now=NOW))["audit"] == 1
    monkeypatch.setenv(ret.ENV_VAR, "30")  # clamped to 365: the 700-day row is older than that
    assert (await ret.purge_expired(db, now=NOW))["audit"] == 1


async def test_roster_tokens_and_claims_are_never_deleted(db, org, regular_user):
    m = MkaMember(org_id=org.id, sf_contact_id="003" + "0" * 15, amc_id="1001", majlis="D", region="G",
                  tanzeem="khuddam", sf_status="Active", active=True, created_at=OLD, updated_at=OLD)
    db.add(m)
    await db.commit()
    await db.refresh(m)
    db.add(MkaMemberClaim(org_id=org.id, member_id=m.id, user_id=regular_user.id, source="profile_gate",
                          status="pending", created_at=OLD))
    db.add(MkaMemberClaimToken(jti="j1", member_id=m.id, claim_epoch=0, issued_at=OLD, expires_at=OLD))
    # an old audit row of a member whose claim is still pending is kept; another member's old row goes
    db.add(MkaMemberAudit(org_id=org.id, member_id=m.id, action="claim_pending", created_at=OLD))
    db.add(MkaMemberAudit(org_id=org.id, member_id=None, action="rate_limited", created_at=OLD))
    await db.commit()
    result = await ret.purge_expired(db, now=NOW)
    assert result["audit"] == 1
    assert await count(db, MkaMember) == 1
    assert await count(db, MkaMemberClaim) == 1
    assert await count(db, MkaMemberClaimToken) == 1
    (kept,) = (await db.execute(select(MkaMemberAudit))).scalars().all()
    assert kept.action == "claim_pending"
