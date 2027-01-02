"""MKA fork: course campaign tables, migration and switch."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from src.db.mka_automation import SEND_KINDS
from src.db.mka_campaigns import MkaCampaign, MkaCampaignCoverage, MkaCourseDue
from src.services.mka import automation_config as cfg

MIGRATION = Path(__file__).resolve().parents[4] / "migrations" / "versions" / "mka_20270101_campaigns.py"
MODELS = [MkaCourseDue, MkaCampaign, MkaCampaignCoverage]
CAMPAIGN_KINDS = ("campaign", "campaign_escalation", "campaign_test")


def test_campaign_kinds_need_their_own_switch(monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_ENABLED", "1")
    monkeypatch.delenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", raising=False)
    for kind in CAMPAIGN_KINDS:
        assert kind in SEND_KINDS
        assert cfg.feature_for_kind(kind) == "campaigns"
    assert cfg.feature_enabled("campaigns") is False
    assert cfg.campaigns_enabled() is False
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "1")
    assert cfg.feature_enabled("campaigns") is True
    assert cfg.campaigns_enabled() is True
    assert cfg.status_snapshot()["features"]["campaigns"] is True
    monkeypatch.delenv("MKA_AUTOMATION_ENABLED")
    assert cfg.campaigns_enabled() is False


def _shape(engine):
    insp = sa.inspect(engine)
    return {
        t: (
            sorted((c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(t)),
            sorted((i["name"], bool(i["unique"])) for i in insp.get_indexes(t)),
            sorted((c["name"], c["sqltext"]) for c in insp.get_check_constraints(t)),
            insp.get_pk_constraint(t)["constrained_columns"],
            sorted(
                (fk["constrained_columns"], fk["referred_table"], fk["options"].get("ondelete"))
                for fk in insp.get_foreign_keys(t)
            ),
        )
        for t in insp.get_table_names()
    }


def test_migration_matches_models():
    spec = importlib.util.spec_from_file_location("mka_campaigns_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.down_revision == "mka_20261219_byok"
    engine, created = sa.create_engine("sqlite://"), sa.create_engine("sqlite://")

    def run(fn):
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            getattr(mod, fn)()

    run("upgrade")
    first = _shape(engine)
    run("upgrade")
    assert _shape(engine) == first
    MkaCampaign.metadata.create_all(created, tables=[m.__table__ for m in MODELS])
    assert first == _shape(created)
    for model in MODELS:
        assert [c[0] for c in first[model.__tablename__][0]] == sorted(model.__table__.columns.keys())
    run("downgrade")
    assert sa.inspect(engine).get_table_names() == []
    engine.dispose()
    created.dispose()


@pytest.mark.parametrize("bad", [{"status": "sent"}, {"schedule": "daily"}])
async def test_campaign_rows_round_trip_and_reject_unknown_values(db, org, bad):
    row = MkaCampaign(campaign_uuid="campaign_a", org_id=org.id, name="n", subject="s", schedule="ramp")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    assert (row.status, row.version, row.course_ids, row.people) == ("draft", 1, [], {})
    assert row.created_at is not None and row.created_at.tzinfo is None
    values = {"campaign_uuid": "campaign_b", "org_id": org.id, "name": "n", "subject": "s", "schedule": "ramp"}
    db.add(MkaCampaign(**{**values, **bad}))
    with pytest.raises(sa.exc.IntegrityError):
        await db.commit()
