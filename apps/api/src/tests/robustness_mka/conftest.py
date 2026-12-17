"""MKA fork: fixtures for the roster-import / claim-token robustness suite."""

from datetime import datetime

import pytest

from src.db.organization_config import OrganizationConfig
from src.tests.robustness_mka.helpers import CLAIM_SECRET, make_client


@pytest.fixture(autouse=True)
def claim_secret(monkeypatch):
    """``MKA_MEMBER_CLAIM_SECRET`` is read at call time; every test here runs with a known dummy."""
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", CLAIM_SECRET)
    return CLAIM_SECRET


@pytest.fixture
async def admin_client(db, org, admin_user):
    """An org-ADMIN session client (``POST /import`` needs an admin session or a Full Access token)."""
    db.add(
        OrganizationConfig(
            org_id=org.id, config={"config_version": "2.0"},
            creation_date=str(datetime.now()), update_date=str(datetime.now()),
        )
    )
    await db.commit()
    async with make_client(db, admin_user.id) as client:
        yield client


@pytest.fixture
async def member_client(db, org, regular_user):
    """A plain org-member session client, for the redeem endpoint (any signed-in account)."""
    async with make_client(db, regular_user.id) as client:
        yield client
