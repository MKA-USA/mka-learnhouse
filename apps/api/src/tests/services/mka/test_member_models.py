"""MKA fork: member roster tables, unique indexes and migration parity."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError

from src.db import mka_member as mm
from src.db.mka_member import (
    CLAIM_METHODS,
    CLAIM_SOURCES,
    CLAIM_STATUSES,
    MkaMember,
    MkaMemberAudit,
    MkaMemberClaim,
    MkaMemberClaimToken,
    MkaMemberCourse,
    MkaMemberImport,
)

MIGRATION = (
    Path(__file__).resolve().parents[4] / "migrations" / "versions" / "mka_20261216_member_roster.py"
)
MODELS = [
    MkaMember,
    MkaMemberClaim,
    MkaMemberClaimToken,
    MkaMemberImport,
    MkaMemberAudit,
    MkaMemberCourse,
]
TABLES = {m.__tablename__ for m in MODELS}


def _load():
    spec = importlib.util.spec_from_file_location("mka_member_migration", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _new_engine():
    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys=ON"))
        for t in ("organization", "user", "course"):
            conn.execute(sa.text(f'CREATE TABLE "{t}" (id INTEGER PRIMARY KEY)'))
        conn.execute(sa.text('INSERT INTO organization (id) VALUES (1), (2)'))
        conn.execute(sa.text('INSERT INTO "user" (id) VALUES (10), (11)'))
    return eng


@pytest.fixture
def engine():
    eng = _new_engine()
    yield eng
    eng.dispose()


@pytest.fixture
def bootstrapped(engine):
    MkaMember.metadata.create_all(engine, tables=[m.__table__ for m in MODELS])
    return engine


def _run(engine, fn):
    mod = _load()
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(mod, fn)()


def _state(engine):
    insp = sa.inspect(engine)
    out = {}
    for t in sorted(TABLES):
        if t in insp.get_table_names():
            out[t] = (
                sorted(c["name"] for c in insp.get_columns(t)),
                sorted((ix["name"], bool(ix["unique"])) for ix in insp.get_indexes(t)),
                sorted(
                    (tuple(fk["constrained_columns"]), fk["referred_table"], fk["options"].get("ondelete"))
                    for fk in insp.get_foreign_keys(t)
                ),
            )
    return out


def _member(conn, **over):
    row = dict(
        org_id=1, sf_contact_id="003AAA000000001AAA", amc_id="1001", first_name="Test",
        last_name="Member", majlis="Boston", region="Northeast", tanzeem="khadim",
        sf_status="active", user_id=None, created_at="2026-01-01", updated_at="2026-01-01",
    )
    row.update(over)
    cols = ", ".join(row)
    params = ", ".join(f":{k}" for k in row)
    conn.execute(sa.text(f"INSERT INTO mka_member ({cols}) VALUES ({params})"), row)


def test_constants():
    assert CLAIM_METHODS == ("import_match", "signup_amc", "claim_link", "qaid_approved", "admin")
    assert CLAIM_STATUSES == ("pending", "approved", "rejected", "superseded", "expired")
    assert CLAIM_SOURCES == ("signup_amc", "profile_gate", "import_match")
    assert mm.MkaMemberCourse.__tablename__ == "mka_member_course"


def test_member_unique_amc_per_org(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn)
        _member(conn, org_id=2, sf_contact_id="003AAA000000002AAA")  # same AMC, other org: fine
    with pytest.raises(IntegrityError):
        with bootstrapped.begin() as conn:
            _member(conn, sf_contact_id="003AAA000000003AAA")  # same org + AMC


def test_member_unique_contact_per_org(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn)
    with pytest.raises(IntegrityError):
        with bootstrapped.begin() as conn:
            _member(conn, amc_id="1002")


def test_member_user_link_unique(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn, user_id=10)
    with pytest.raises(IntegrityError):
        with bootstrapped.begin() as conn:
            _member(conn, sf_contact_id="003AAA000000002AAA", amc_id="1002", user_id=10)
    with bootstrapped.begin() as conn:  # two NULL links and NULL amc_ids never collide
        _member(conn, sf_contact_id="003AAA000000003AAA", amc_id=None)
        _member(conn, sf_contact_id="003AAA000000004AAA", amc_id=None)


def test_member_defaults(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn)
        row = conn.execute(sa.text("SELECT active, claim_epoch FROM mka_member")).one()
    assert (bool(row.active), row.claim_epoch) == (False, 0)


def test_claim_unique_member_user(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn)
        mid = conn.execute(sa.text("SELECT id FROM mka_member")).scalar_one()
        claim = dict(org_id=1, member_id=mid, user_id=10, source="signup_amc", status="pending",
                     created_at="2026-01-01")
        ins = sa.text("INSERT INTO mka_member_claim (org_id, member_id, user_id, source, status, created_at) "
                      "VALUES (:org_id, :member_id, :user_id, :source, :status, :created_at)")
        conn.execute(ins, claim)
    with pytest.raises(IntegrityError):
        with bootstrapped.begin() as conn:
            conn.execute(ins, claim)


def test_member_course_unique_and_cascade(bootstrapped):
    with bootstrapped.begin() as conn:
        conn.execute(sa.text("INSERT INTO course (id) VALUES (5)"))
        conn.execute(sa.text("INSERT INTO mka_member_course (org_id, course_id) VALUES (1, 5)"))
    with pytest.raises(IntegrityError):
        with bootstrapped.begin() as conn:
            conn.execute(sa.text("INSERT INTO mka_member_course (org_id, course_id, department) VALUES (1, 5, 'x')"))
    with bootstrapped.begin() as conn:
        conn.execute(sa.text("DELETE FROM course WHERE id = 5"))
        assert conn.execute(sa.text("SELECT count(*) FROM mka_member_course")).scalar_one() == 0


def test_member_user_delete_sets_null(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn, user_id=10)
        conn.execute(sa.text('DELETE FROM "user" WHERE id = 10'))
        assert conn.execute(sa.text("SELECT user_id FROM mka_member")).scalar_one() is None


def test_revision_chain():
    mod = _load()
    assert mod.revision == "mka_20261216_member_roster"
    assert mod.down_revision == "mka_20261216_merge_200"
    assert len(mod.revision) <= 32


def test_migration_idempotent_member_roster(engine):
    _run(engine, "upgrade")
    first = _state(engine)
    assert set(first) == TABLES
    _run(engine, "upgrade")
    assert _state(engine) == first


def test_upgrade_after_create_all_bootstrap(bootstrapped):
    before = _state(bootstrapped)
    assert set(before) == TABLES
    _run(bootstrapped, "upgrade")
    assert _state(bootstrapped) == before


def test_migration_matches_create_all(engine):
    other = _new_engine()
    MkaMember.metadata.create_all(other, tables=[m.__table__ for m in MODELS])
    _run(engine, "upgrade")
    assert _state(engine) == _state(other)
    other.dispose()


def test_upgrade_adds_only_missing_index(bootstrapped):
    with bootstrapped.begin() as conn:
        conn.execute(sa.text("DROP INDEX ix_mka_member_org_region"))
    _run(bootstrapped, "upgrade")
    names = {n for n, _ in _state(bootstrapped)["mka_member"][1]}
    assert "ix_mka_member_org_region" in names


def test_downgrade_removes_everything_and_repeat_is_noop(engine):
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    assert _state(engine) == {}
    _run(engine, "downgrade")
    assert _state(engine) == {}


def test_member_link_status_columns_are_nullable_and_default_null(bootstrapped):
    with bootstrapped.begin() as conn:
        _member(conn)
        row = conn.execute(sa.text("SELECT link_status, provisional_until, owner_notice FROM mka_member")).one()
    assert tuple(row) == (None, None, None)


def test_upgrade_adds_link_columns_to_a_table_created_before_them(engine):
    """The API bootstraps tables at startup, so the table may predate link_status / provisional_until."""
    MkaMember.metadata.create_all(engine, tables=[m.__table__ for m in MODELS])
    with engine.begin() as conn:
        conn.execute(sa.text("ALTER TABLE mka_member DROP COLUMN link_status"))
        conn.execute(sa.text("ALTER TABLE mka_member DROP COLUMN provisional_until"))
        conn.execute(sa.text("ALTER TABLE mka_member DROP COLUMN owner_notice"))
    _run(engine, "upgrade")
    cols = {c["name"] for c in sa.inspect(engine).get_columns("mka_member")}
    assert {"link_status", "provisional_until", "owner_notice"} <= cols
    _run(engine, "upgrade")  # idempotent
