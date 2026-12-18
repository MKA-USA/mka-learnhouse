"""MKA fork: typed AMC IDs never reach the roster audit trail in full (issue #74). Synthetic data only."""

import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberAudit
from src.services.mka.member_claim import claim_by_amc
from src.services.mka.member_link import mask_amc
from src.tests.services.mka.test_member_claim import fake_rate_limit, mk_member, mk_user, request  # noqa: F401

TYPED = "AMC-98765432"


def test_mask_amc_keeps_only_the_last_two():
    assert mask_amc("1234567") == "***67"
    assert mask_amc("AMC-98765432") == "***32"
    assert mask_amc("12345") == "***45"  # a 5-digit AMC ID must not keep 4 of its 5 digits (security review L1)
    assert mask_amc("123") == "***23"
    assert mask_amc("12") == "***"
    assert mask_amc("1") == "***"
    assert mask_amc("") == "***"
    assert mask_amc(" 123456 ") == "***56"
    assert mask_amc(None) == "none"


async def _reasons(db) -> list[str]:
    rows = (await db.execute(select(MkaMemberAudit))).scalars().all()
    return [a.reason or "" for a in rows]


def _assert_masked(reasons: list[str]) -> None:
    assert reasons, "the outcome wrote no audit row"
    assert not any("98765432" in r or TYPED in r for r in reasons), reasons
    assert any("amc=***32" in r for r in reasons), reasons


async def test_unknown_amc_audit_is_masked(db, org):
    u = await mk_user(db, org, 1)
    await claim_by_amc(db, request(), u, TYPED, "profile_gate")
    _assert_masked(await _reasons(db))


async def test_matching_claim_audit_is_masked(db, org):
    u = await mk_user(db, org, 1)
    await mk_member(db, org.id, 1, TYPED)
    with patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        await claim_by_amc(db, request(), u, TYPED, "profile_gate")
    _assert_masked(await _reasons(db))
    assert (await db.execute(select(MkaMember.amc_id))).scalar() == TYPED  # the roster row itself is untouched


async def test_last_name_mismatch_audit_is_masked(db, org):
    u = await mk_user(db, org, 1, last="Rana")
    await mk_member(db, org.id, 1, TYPED, last="Khan")
    await claim_by_amc(db, request(), u, TYPED, "signup_amc")
    _assert_masked(await _reasons(db))


async def test_contested_claim_audit_is_masked(db, org):
    holder = await mk_user(db, org, 1)
    rival = await mk_user(db, org, 2, last="Rana", verified=False)
    await mk_member(db, org.id, 1, TYPED)
    await claim_by_amc(db, request(), rival, TYPED, "signup_amc")  # pending (unverified)
    with patch("src.services.mka.member_link.sync_member_groups_after_save", new=AsyncMock()):
        await claim_by_amc(db, request(), holder, TYPED, "signup_amc")
    rival.email_verified = True
    await db.commit()
    await claim_by_amc(db, request(), rival, TYPED, "signup_amc")
    reasons = await _reasons(db)
    assert any(r.startswith("was ") for r in reasons)  # claim_contested was written
    _assert_masked(reasons)


async def test_rate_limited_audit_is_masked(db, org, fake_rate_limit):  # noqa: F811
    u = await mk_user(db, org, 1)
    fake_rate_limit.side_effect = lambda *a, **k: (False, 99, 60)
    await claim_by_amc(db, request(), u, TYPED, "signup_amc")
    _assert_masked(await _reasons(db))


# --- the data migration ---
def _load_migration():
    path = Path(__file__).resolve().parents[3] / ".." / "migrations" / "versions" / "mka_20261217_mask_audit_amc.py"
    spec = importlib.util.spec_from_file_location("mka_mask_audit_amc", path.resolve())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "before, after",
    [
        ("rate_limited amc=AMC-98765432", "rate_limited amc=***5432"),
        ("amc=1234567", "amc=***4567"),
        ("amc=123", "amc=***"),
        ("signup_amc: last_name_mismatch amc=1234567", "signup_amc: last_name_mismatch amc=***4567"),
        ("profile_gate: email_unverified amc=1234567 (revived)", "profile_gate: email_unverified amc=***4567 (revived)"),
        ("was email_unverified amc=1234567", "was email_unverified amc=***4567"),
        ("amc 1234567 moved to user 12", "amc ***4567 moved to user 12"),
        ("amc=has spaces 9999", "amc=***9999"),
        ("amc=***4567", "amc=***4567"),  # already masked: untouched
        ("was x amc=None", "was x amc=None"),
        ("amc cleared on unlink", "amc cleared on unlink"),
        ("provisional link no longer held", "provisional link no longer held"),
    ],
)
def test_migration_masks_existing_reasons(before, after):
    mod = _load_migration()
    assert mod.mask_reason(before) == after
    assert mod.mask_reason(after) == after  # idempotent
    assert mod.down_revision == "mka_20261217_view_audit" and len(mod.revision) <= 32
