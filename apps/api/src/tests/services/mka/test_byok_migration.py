"""MKA fork: the mka_byok migration must be idempotent and match the models."""

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from src.db.mka_byok import MkaUserAiKey, MkaUserAiKeyAudit, MkaUserAiKeyEpoch

MIGRATION = Path(__file__).resolve().parents[4] / "migrations" / "versions" / "mka_20261219_byok.py"
MODELS = [MkaUserAiKey, MkaUserAiKeyEpoch, MkaUserAiKeyAudit]


def test_upgrade_matches_models_twice_and_downgrades():
    spec = importlib.util.spec_from_file_location("mka_byok_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.down_revision == "mka_20261218_goals"
    engine = sa.create_engine("sqlite://")

    def run(fn):
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            getattr(mod, fn)()

    run("upgrade")
    run("upgrade")
    insp = sa.inspect(engine)
    for model in MODELS:
        table = model.__table__
        assert {c["name"] for c in insp.get_columns(table.name)} == set(table.columns.keys())
        assert {i["name"] for i in insp.get_indexes(table.name)} == {i.name for i in table.indexes}
    run("downgrade")
    assert sa.inspect(engine).get_table_names() == []
    engine.dispose()
