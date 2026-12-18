"""MKA fork: department goals tables (models + migration head)."""

import warnings
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from src.db.mka_goals import (
    MkaGoalMilestone,
    MkaGoalProgram,
    MkaGoalProgramCourse,
    MkaGoalSnapshot,
    MkaGoalTarget,
)

MIGRATIONS = Path(__file__).resolve().parents[4] / "migrations"
NOW = "2026-12-18T00:00:00"


async def _program(db, org) -> MkaGoalProgram:
    await db.exec(text("PRAGMA foreign_keys=ON"))
    prog = MkaGoalProgram(
        program_uuid="goalprog_test",
        org_id=org.id,
        department="Tarbiyyat",
        term="2026-27",
        name="Test program",
        created_at=NOW,
        updated_at=NOW,
    )
    db.add(prog)
    await db.commit()
    await db.refresh(prog)
    return prog


async def _count(db, model) -> int:
    return len((await db.exec(select(model))).all())


async def test_tables_create_and_cascade(db, org, course, activity):
    prog = await _program(db, org)
    db.add(MkaGoalProgramCourse(program_id=prog.id, course_id=course.id, position=0))
    ms = MkaGoalMilestone(program_id=prog.id, name="Lesson 1", anchor_activity_id=activity.id, created_at=NOW)
    db.add(ms)
    await db.commit()
    await db.refresh(ms)
    db.add(MkaGoalTarget(program_id=prog.id, quarter=1, metric="M1", target_value=50.0, updated_at=NOW))
    db.add(MkaGoalTarget(
        program_id=prog.id, quarter=1, metric="M3", milestone_id=ms.id, target_value=20.0, updated_at=NOW
    ))
    db.add(MkaGoalSnapshot(
        org_id=org.id, program_id=prog.id, snapshot_date="2026-12-18", region="East", majlis="Alpha",
        milestones={str(ms.id): 3}, passed={}, created_at=NOW,
    ))
    await db.commit()
    for model in (MkaGoalProgramCourse, MkaGoalMilestone, MkaGoalTarget, MkaGoalSnapshot):
        assert await _count(db, model) >= 1

    await db.delete(prog)
    await db.commit()
    for model in (MkaGoalProgram, MkaGoalProgramCourse, MkaGoalMilestone, MkaGoalTarget, MkaGoalSnapshot):
        assert await _count(db, model) == 0


async def test_target_unique(db, org):
    prog = await _program(db, org)
    db.add(MkaGoalTarget(program_id=prog.id, quarter=2, metric="M1", target_value=10.0, updated_at=NOW))
    await db.commit()
    db.add(MkaGoalTarget(program_id=prog.id, quarter=2, metric="M1", target_value=20.0, updated_at=NOW))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_program_course_and_snapshot_unique(db, org, course):
    prog = await _program(db, org)
    pid, cid, oid = prog.id, course.id, org.id
    db.add(MkaGoalProgramCourse(program_id=pid, course_id=cid, position=0))
    await db.commit()
    db.add(MkaGoalProgramCourse(program_id=pid, course_id=cid, position=1))
    with pytest.raises(IntegrityError):
        await db.commit()
    await db.rollback()

    snap = dict(org_id=oid, program_id=pid, snapshot_date="2026-12-18", region="East", majlis="Alpha",
                created_at=NOW)
    db.add(MkaGoalSnapshot(**snap))
    await db.commit()
    db.add(MkaGoalSnapshot(**snap))
    with pytest.raises(IntegrityError):
        await db.commit()


def test_single_alembic_head_descending_from_the_goals_revision():
    """Not pinned to a literal: a later fork migration or an upstream-sync merge revision must not turn this red."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        script = ScriptDirectory.from_config(config)
        heads = script.get_heads()
        assert len(heads) == 1, heads
        ancestry = {rev.revision for rev in script.iterate_revisions(heads[0], "base")}
    assert "mka_20261218_goals" in ancestry


# --- migration ---------------------------------------------------------------------------------------------------

import importlib.util  # noqa: E402

import sqlalchemy as sa  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from alembic.operations import Operations  # noqa: E402

MIGRATION = MIGRATIONS / "versions" / "mka_20261218_goals.py"
MODELS = [MkaGoalProgram, MkaGoalProgramCourse, MkaGoalMilestone, MkaGoalTarget, MkaGoalSnapshot]


def _migration():
    spec = importlib.util.spec_from_file_location("mka_goals_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def sync_engine():
    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        for parent in ("organization", "course", "activity", "assignment"):
            conn.execute(sa.text(f"CREATE TABLE {parent} (id INTEGER PRIMARY KEY)"))
    yield eng
    eng.dispose()


def _run(engine, fn):
    mod = _migration()
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(mod, fn)()


def _shape(engine):
    insp = sa.inspect(engine)
    return {t: sorted(c["name"] for c in insp.get_columns(t)) for t in (m.__tablename__ for m in MODELS)}


def test_migration_upgrade_downgrade_idempotent(sync_engine):
    _run(sync_engine, "upgrade")
    _run(sync_engine, "upgrade")
    assert set(sa.inspect(sync_engine).get_table_names()) >= {m.__tablename__ for m in MODELS}
    _run(sync_engine, "downgrade")
    assert not {m.__tablename__ for m in MODELS} & set(sa.inspect(sync_engine).get_table_names())


def test_migration_matches_models(sync_engine):
    _run(sync_engine, "upgrade")
    migrated = _shape(sync_engine)
    # Compare column sets with the models (indexes are covered by the uniqueness tests).
    for model in MODELS:
        assert migrated[model.__tablename__] == sorted(c.name for c in model.__table__.columns)


def test_migrated_target_unique_collides_on_null(sync_engine):
    _run(sync_engine, "upgrade")
    ins = sa.text(
        "INSERT INTO mka_goal_target (program_id, quarter, metric, target_value, updated_at) "
        "VALUES (1, 1, 'M1', 5, 'x')"
    )
    with sync_engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO organization (id) VALUES (1)"))
        conn.execute(sa.text(
            "INSERT INTO mka_goal_program (id, program_uuid, org_id, department, term, name, created_at, updated_at) "
            "VALUES (1, 'goalprog_x', 1, 'D', '2026-27', 'n', 'x', 'x')"
        ))
        conn.execute(ins)
    with pytest.raises(IntegrityError):
        with sync_engine.begin() as conn:
            conn.execute(ins)
