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
CLEAR = "src.routers.mka_attributes.clear_reset_codes"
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
    clear = kw.pop("clear", MagicMock(return_value=True))
    params = {"org_slug": org.slug, **({"force": "true"} if kw.pop("force", False) else {})}
    async with _client(db, caller) as c:
        with patch(RESET, reset), patch(REVOKE, revoke), patch(CLEAR, clear):
            r = await c.post(f"{BASE}/{user_id}/handover", params=params)
    handover.clear = clear
    return r, reset, revoke


async def stored(db, uid):
    return await db.get(User, uid, populate_existing=True)


async def test_admin_hands_over_an_office_account(db, org, world, admin_user):
    r, reset, revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    assert r.json() == {"status": "handed_over", "sessions_revoked": True, "reset_codes_cleared": True, "reset_email": "sent"}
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
    await handover(db, admin_user, OFFICE_ID, org, force=True)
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


# --- round 2: who may be handed over ---------------------------------------------------------------------------------


async def refused_audits(db):
    rows = (await db.execute(select(MkaUserAttributesAudit).where(MkaUserAttributesAudit.action == "office_handover_refused"))).scalars().all()
    return [(r.user_id, r.actor_user_id, r.reason) for r in rows]


async def test_an_admin_overridden_effective_flag_does_not_make_an_office_account(db, org, world, admin_user):
    """Only the identity parser's view of the EMAIL decides: an override on a personal account must not unlock it."""
    from src.db.mka_user_attributes import MkaUserAttributes

    row = (await db.execute(select(MkaUserAttributes).where(MkaUserAttributes.user_id == PERSONAL_ID))).scalars().first()
    assert row is not None
    row.eff_is_officeholder = True
    db.add(row)
    await db.commit()
    r, reset, revoke = await handover(db, admin_user, PERSONAL_ID, org)
    assert r.status_code == 409
    reset.assert_not_awaited()
    assert (await stored(db, PERSONAL_ID)).password == OLD_HASH


async def test_an_office_email_with_a_cleared_effective_flag_is_still_an_office_account(db, org, world, admin_user):
    """The converse: the parser says role mailbox, an override says no: the parser wins (the handover is a safety
    action, an override must not make a mailbox un-handoverable)."""
    from src.db.mka_user_attributes import MkaUserAttributes

    row = (await db.execute(select(MkaUserAttributes).where(MkaUserAttributes.user_id == OFFICE_ID))).scalars().first()
    row.eff_is_officeholder = False
    db.add(row)
    await db.commit()
    r, _reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 200


@pytest.mark.parametrize("role_id", [1, 2])  # admin, maintainer
async def test_an_account_holding_admin_or_maintainer_anywhere_is_refused_and_audited(db, org, other_org, world, admin_user, role_id):
    now = str(datetime.now())
    db.add(UserOrganization(user_id=OFFICE_ID, org_id=other_org.id, role_id=role_id, creation_date=now, update_date=now))
    await db.commit()
    r, reset, revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 403
    reset.assert_not_awaited()
    revoke.assert_not_called()
    assert (await stored(db, OFFICE_ID)).password == OLD_HASH
    assert len(await refused_audits(db)) == 1 and (await refused_audits(db))[0][:2] == (OFFICE_ID, admin_user.id)


async def test_an_admin_role_in_this_org_is_refused(db, org, world, admin_user):
    row = (await db.execute(select(UserOrganization).where(UserOrganization.user_id == OFFICE_ID, UserOrganization.org_id == org.id))).scalars().one()
    row.role_id = 1
    db.add(row)
    await db.commit()
    r, _reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 403
    assert (await stored(db, OFFICE_ID)).password == OLD_HASH


async def test_backoffice_staff_is_refused(db, org, world, admin_user):
    user = await stored(db, OFFICE_ID)
    user.is_backoffice_staff = True
    db.add(user)
    await db.commit()
    r, reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 403
    reset.assert_not_awaited()
    assert (await stored(db, OFFICE_ID)).password == OLD_HASH
    assert len(await refused_audits(db)) == 1


async def test_the_caller_cannot_hand_over_their_own_account(db, org, world, admin_user):
    r, reset, revoke = await handover(db, admin_user, admin_user.id, org)
    assert r.status_code == 403
    reset.assert_not_awaited()
    revoke.assert_not_called()
    assert [(u, a) for u, a, _ in await refused_audits(db)] == [(admin_user.id, admin_user.id)]


# --- round 2: outstanding reset codes -------------------------------------------------------------------------------


async def test_outstanding_reset_codes_are_deleted_before_the_new_one_goes_out(db, org, world, admin_user):
    order = MagicMock()
    clear = MagicMock(return_value=True)
    reset = AsyncMock(return_value="ok")
    order.attach_mock(clear, "clear")
    order.attach_mock(reset, "reset")
    r, _reset, _revoke = await handover(db, admin_user, OFFICE_ID, org, clear=clear, reset=reset)
    assert r.json()["reset_codes_cleared"] is True
    clear.assert_called_once_with("user_10")  # the account's user_uuid: org-scoped and platform-scoped codes alike
    assert [c[0] for c in order.mock_calls] == ["clear", "reset"]  # a code the old holder asked for dies first


async def test_a_redis_failure_clearing_codes_is_a_partial_handover_and_says_so(db, org, world, admin_user):
    r, reset, _revoke = await handover(db, admin_user, OFFICE_ID, org, clear=MagicMock(return_value=False))
    assert r.status_code == 200
    assert r.json()["reset_codes_cleared"] is False and r.json()["sessions_revoked"] is True
    assert (await stored(db, OFFICE_ID)).password != OLD_HASH  # the lock-out itself still happened


def test_clear_reset_codes_removes_org_and_platform_keys_of_that_user_only():
    from src.services.mka.office_handover import clear_reset_codes

    class FakeRedis:
        def __init__(self):
            self.keys = {
                "pwd_reset:user:user_10:org:org_x:code:AAAA1111": 1,
                "pwd_reset:user:user_10:platform:code:BBBB2222": 1,
                "pwd_reset:user:user_11:org:org_x:code:CCCC3333": 1,
                "pwd_reset_ip:1.2.3.4": 1,
            }

        def scan_iter(self, match, count=100):
            prefix = match.rstrip("*")
            return [k for k in list(self.keys) if k.startswith(prefix)]

        def delete(self, *keys):
            for k in keys:
                self.keys.pop(k, None)

    fake = FakeRedis()
    assert clear_reset_codes("user_10", redis_client=fake) is True
    assert sorted(fake.keys) == ["pwd_reset:user:user_11:org:org_x:code:CCCC3333", "pwd_reset_ip:1.2.3.4"]


def test_clear_reset_codes_reports_a_redis_error_instead_of_hiding_it():
    from src.services.mka.office_handover import clear_reset_codes

    class Broken:
        def scan_iter(self, match, count=100):
            raise ConnectionError("redis down")

    assert clear_reset_codes("user_10", redis_client=Broken()) is False


# --- round 3: idempotency and audited 409s -------------------------------------------------------------------------


async def test_a_second_handover_within_24h_is_refused_unless_forced(db, org, world, admin_user):
    first, _r, _v = await handover(db, admin_user, OFFICE_ID, org)
    assert first.status_code == 200
    password_after_first = (await stored(db, OFFICE_ID)).password
    second, reset, revoke = await handover(db, admin_user, OFFICE_ID, org)  # a double click / retry
    assert second.status_code == 409
    reset.assert_not_awaited()
    revoke.assert_not_called()
    assert (await stored(db, OFFICE_ID)).password == password_after_first  # the new holder's password is not randomised again
    assert len(await refused_audits(db)) == 1
    forced, _r2, _v2 = await handover(db, admin_user, OFFICE_ID, org, force=True)
    assert forced.status_code == 200
    assert (await stored(db, OFFICE_ID)).password != password_after_first


async def test_a_handover_older_than_24h_does_not_block_the_next_one(db, org, world, admin_user):
    from datetime import timedelta

    await handover(db, admin_user, OFFICE_ID, org)
    row = (await db.execute(select(MkaUserAttributesAudit).where(MkaUserAttributesAudit.action == "office_handover"))).scalars().one()
    row.at = row.at - timedelta(hours=25)
    db.add(row)
    await db.commit()
    again, _r, _v = await handover(db, admin_user, OFFICE_ID, org)
    assert again.status_code == 200


async def test_the_409_refusals_are_audited_too(db, org, other_org, world, admin_user):
    not_office, _r, _v = await handover(db, admin_user, PERSONAL_ID, org)
    assert not_office.status_code == 409
    now = str(datetime.now())
    db.add(UserOrganization(user_id=OFFICE_ID, org_id=other_org.id, role_id=4, creation_date=now, update_date=now))
    await db.commit()
    shared, _r2, _v2 = await handover(db, admin_user, OFFICE_ID, org)
    assert shared.status_code == 409
    audits = await refused_audits(db)
    assert [(u, a) for u, a, _ in audits] == [(PERSONAL_ID, admin_user.id), (OFFICE_ID, admin_user.id)]
    assert "not an office account" in audits[0][2] and "other organizations" in audits[1][2]


async def test_the_handover_locks_the_account_row_before_the_24h_check(db, org, world, admin_user):
    """CodeRabbit (PR 82): two overlapping non-forced handovers must serialize on the account row, so the second one
    sees the first one's audit row instead of both passing the 24-hour check."""
    from src.tests.lock_spy import watch_row_locks

    log = watch_row_locks(db)
    real = svc.recent_handover

    async def spy(session, user_id, hours=24):
        log.append("recent_handover")
        return await real(session, user_id, hours)

    with patch.object(svc, "recent_handover", spy):
        r, _reset, _revoke = await handover(db, admin_user, OFFICE_ID, org)
    assert r.status_code == 200, r.text
    locks = [i for i, e in enumerate(log) if e != "recent_handover" and "user" in e[1]]
    assert locks and min(locks) < log.index("recent_handover")
