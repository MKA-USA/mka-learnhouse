"""MKA fork: POST /mka/attributes/office-accounts/{user_id}/handover (security review M6). Synthetic data only.

The Nov 1 handover of a role mailbox: the old holder's sessions die, the password becomes unknown, and the standard
reset email goes to the office mailbox. Admin only, office accounts only, audited."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.mka_user_attributes import MkaUserAttributesAudit
from src.db.organization_config import OrganizationConfig
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.mka import attributes as svc

BASE = "/api/v1/mka/attributes/office-accounts"
RESET = "src.routers.mka_attributes.send_reset_password_code"
REVOKE = "src.routers.mka_attributes.revoke_user_sessions_before"
OLD_HASH = "old-holder-password-hash"

OFFICE_ID, PERSONAL_ID, MAINTAINER_ID, OTHER_ORG_OFFICE_ID = 10, 14, 20, 30


async def _member(db, org, uid, email, role_id=4):
    now = str(datetime.now())
    db.add(User(id=uid, username=f"u{uid}", first_name="F", last_name="L", email=email, password=OLD_HASH,
                user_uuid=f"user_{uid}", signup_method="google", creation_date=now, update_date=now))
    await db.commit()
    db.add(UserOrganization(user_id=uid, org_id=org.id, role_id=role_id, creation_date=now, update_date=now))
    await db.commit()


@pytest.fixture
async def world(db, org, other_org, admin_user, regular_user):
    await _member(db, org, OFFICE_ID, "tabligh.albany@mkausa.org")  # a role mailbox
    await _member(db, org, PERSONAL_ID, "john.smith@mkausa.org")  # a personal account
    await _member(db, org, MAINTAINER_ID, "maint.person@mkausa.org", role_id=2)
    await _member(db, other_org, OTHER_ORG_OFFICE_ID, "taleem.boston@mkausa.org")
    for o in (org, other_org):
        db.add(OrganizationConfig(org_id=o.id, config={"config_version": "2.0"},
                                  creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    await svc.recompute_users(db)


def _client(db, user):
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def handover(db, caller, user_id, org, **kw):
    reset = kw.pop("reset", AsyncMock(return_value="ok"))
    revoke = kw.pop("revoke", MagicMock(return_value=True))
    async with _client(db, caller) as c:
        with patch(RESET, reset), patch(REVOKE, revoke):
            r = await c.post(f"{BASE}/{user_id}/handover", params={"org_slug": org.slug})
    return r, reset, revoke


async def stored(db, uid):
    return await db.get(User, uid, populate_existing=True)


async def test_admin_hands_over_an_office_account(db, org, world, admin_user):
    r, reset, revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    assert r.json() == {"status": "handed_over", "sessions_revoked": True, "reset_email": "sent"}
    office = await stored(db, OFFICE_ID)
    assert office.password != OLD_HASH and office.password.startswith("$argon2")  # random, unknown to anyone
    assert office.password_changed_at is not None  # every earlier session and refresh token dies on this stamp
    revoke.assert_called_once_with(OFFICE_ID)
    reset.assert_awaited_once()
    args = reset.await_args.args
    assert args[3] == org.id and args[4] == "tabligh.albany@mkausa.org"  # the standard reset flow, to the office mailbox
    assert (await stored(db, PERSONAL_ID)).password == OLD_HASH  # nobody else is touched


async def test_each_handover_sets_a_fresh_random_password(db, org, world, admin_user):
    await handover(db, admin_user, OFFICE_ID, org)
    first = (await stored(db, OFFICE_ID)).password
    await handover(db, admin_user, OFFICE_ID, org)
    assert (await stored(db, OFFICE_ID)).password != first


async def test_only_office_accounts_can_be_handed_over(db, org, world, admin_user):
    r, reset, revoke = await handover(db, admin_user, PERSONAL_ID, org)
    assert r.status_code == 409
    reset.assert_not_awaited()
    revoke.assert_not_called()
    assert (await stored(db, PERSONAL_ID)).password == OLD_HASH


@pytest.mark.parametrize("who", ["regular", "maintainer"])
async def test_non_admins_are_refused(db, org, world, regular_user, who):
    caller = regular_user if who == "regular" else await db.get(User, MAINTAINER_ID)
    r, reset, revoke = await handover(db, caller, OFFICE_ID, org)
    assert r.status_code == 403
    reset.assert_not_awaited()
    revoke.assert_not_called()
    assert (await stored(db, OFFICE_ID)).password == OLD_HASH


async def test_an_account_outside_the_admins_org_is_refused(db, org, world, admin_user):
    r, reset, revoke = await handover(db, admin_user, OTHER_ORG_OFFICE_ID, org)
    assert r.status_code in (403, 404)
    reset.assert_not_awaited()
    assert (await stored(db, OTHER_ORG_OFFICE_ID)).password == OLD_HASH


async def test_an_account_shared_with_another_org_is_refused(db, org, other_org, world, admin_user):
    now = str(datetime.now())
    db.add(UserOrganization(user_id=OFFICE_ID, org_id=other_org.id, role_id=4, creation_date=now, update_date=now))
    await db.commit()
    r, reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 409  # one admin must not lock the account out of another org
    reset.assert_not_awaited()
    assert (await stored(db, OFFICE_ID)).password == OLD_HASH


async def test_handover_is_audited_without_secrets(db, org, world, admin_user):
    await handover(db, admin_user, OFFICE_ID, org)
    rows = (await db.execute(select(MkaUserAttributesAudit).where(MkaUserAttributesAudit.action == "office_handover"))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert (row.user_id, row.actor_user_id) == (OFFICE_ID, admin_user.id)
    text = f"{row.reason} {row.before} {row.after}"
    assert "argon2" not in text and OLD_HASH not in text  # never a hash or a password in the trail


async def test_a_failed_reset_email_still_locks_the_old_holder_out_and_says_so(db, org, world, admin_user):
    from fastapi import HTTPException

    failing = AsyncMock(side_effect=HTTPException(status_code=500, detail="Issue with sending reset code"))
    r, _reset, revoke = await handover(db, admin_user, OFFICE_ID, org, reset=failing)
    assert r.status_code == 200
    assert r.json()["reset_email"] == "failed" and r.json()["status"] == "handed_over"
    assert (await stored(db, OFFICE_ID)).password != OLD_HASH
    revoke.assert_called_once()


async def test_redis_down_is_reported_not_hidden(db, org, world, admin_user):
    r, _reset, _revoke = await handover(db, admin_user, OFFICE_ID, org, revoke=MagicMock(return_value=False))
    assert r.status_code == 200
    # the password_changed_at stamp still kills every older session; only the extra Redis cutoff is missing
    assert r.json()["sessions_revoked"] is False
    assert (await stored(db, OFFICE_ID)).password_changed_at is not None


async def test_google_only_mailbox_skips_the_reset_email(db, org, world, admin_user, monkeypatch):
    monkeypatch.setenv("MKA_GOOGLE_ONLY_DOMAINS", "mkausa.org")
    r, reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 200
    assert r.json()["reset_email"] == "skipped_google_only"  # password sign-in is blocked for this domain anyway
    reset.assert_not_awaited()
    assert (await stored(db, OFFICE_ID)).password != OLD_HASH
