from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException
from sqlmodel import select

from src.db.mka_user_profile import MkaUserProfile
from src.db.users import User, UserCreate
from src.services.users.mka_profile import profile_status
from src.services.users.users import create_user, create_user_without_org


def _signup_patches():
    stack = ExitStack()
    for target, kwargs in [
        ("src.services.users.users.validate_password_complexity", {"return_value": Mock(is_valid=True)}),
        ("src.services.users.users.check_limits_with_usage", {}),
        ("src.services.users.users.increase_feature_usage", {}),
        ("src.services.users.users.track", {"new_callable": AsyncMock}),
        ("src.services.users.users.dispatch_webhooks", {"new_callable": AsyncMock}),
        ("src.services.users.users.send_account_creation_email", {}),
        ("src.services.users.email_verification.send_verification_email", {"new_callable": AsyncMock}),
        ("src.services.users.users.get_deployment_mode", {"return_value": "oss"}),
        ("src.services.users.users.authorization_verify_based_on_roles_and_authorship", {"new_callable": AsyncMock}),
    ]:
        stack.enter_context(patch(target, **kwargs))
    return stack


def _body(name, **extra):
    return UserCreate(
        username=name, first_name="F", last_name="L",
        email=f"{name}@test.com", password="Passw0rd!x", **extra,
    )


async def _user_count(db):
    return len((await db.execute(select(User))).scalars().all())


@pytest.mark.asyncio
async def test_email_signup_stores_profile_and_derives_region(mock_request, db, admin_user, org):
    with _signup_patches():
        created = await create_user(
            mock_request, db, admin_user,
            _body("p1", mka_profile={"majlis": "Baltimore", "region": "Midwest", "amc_id": "42"}),
            org.id,
        )
    s = await profile_status(db, created.id)
    assert (s["majlis"], s["region"], s["amc_id"]) == ("Baltimore", "East", None)  # AMC is a claim request only


@pytest.mark.asyncio
async def test_email_signup_without_majlis_is_422_and_creates_no_user(mock_request, db, admin_user, org):
    before = await _user_count(db)
    with _signup_patches(), pytest.raises(HTTPException) as e:
        await create_user(mock_request, db, admin_user, _body("p2"), org.id)
    assert e.value.status_code == 422
    assert await _user_count(db) == before


@pytest.mark.asyncio
async def test_duplicate_amc_at_signup_is_not_a_409(mock_request, db, admin_user, org):
    with _signup_patches():
        await create_user(mock_request, db, admin_user,
                          _body("p3", mka_profile={"majlis": "Zion", "amc_id": "5"}), org.id)
    before = await _user_count(db)
    with _signup_patches():  # no 409: it would be an unauthenticated "is this AMC registered" oracle
        second = await create_user(mock_request, db, admin_user,
                                   _body("p4", mka_profile={"majlis": "Zion", "amc_id": "5"}), org.id)
    assert await _user_count(db) == before + 1
    assert (await profile_status(db, second.id))["amc_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fn", ["create_user", "create_user_without_org"])
async def test_forbidden_signup_403_and_profile_validation_not_reached(
    fn, mock_request, db, admin_user, org
):
    # An org that disallows signup is refused before the profile is even validated.
    await upsert_taken_amc(db)
    forbidden = HTTPException(status_code=403, detail="nope")
    with _signup_patches(), \
            patch("src.services.users.users.rbac_check", AsyncMock(side_effect=forbidden)), \
            patch("src.services.users.users.validate_signup_profile", AsyncMock()) as v:
        args = (mock_request, db, admin_user, _body("p9", mka_profile={"majlis": "Zion", "amc_id": "9"}))
        with pytest.raises(HTTPException) as e:
            if fn == "create_user":
                await create_user(*args, org.id)
            else:
                await create_user_without_org(*args)
    assert e.value.status_code == 403
    v.assert_not_called()


async def upsert_taken_amc(db):
    from src.services.users.mka_profile import MkaProfileIn, upsert_profile

    holder = User(
        username="holder9", first_name="H", last_name="L", email="holder9@test.com",
        password="x", user_uuid="user_holder9",
        creation_date="2026-01-01", update_date="2026-01-01",
    )
    db.add(holder)
    await db.commit()
    await db.refresh(holder)
    await upsert_profile(db, holder.id, MkaProfileIn(majlis="Zion", amc_id="9"), actor="admin")


@pytest.mark.asyncio
async def test_oauth_signup_without_profile_succeeds_and_is_incomplete(mock_request, db, admin_user, org):
    with _signup_patches():
        created = await create_user(
            mock_request, db, admin_user, _body("g1"), org.id,
            is_oauth=True, signup_provider="google",
        )
    assert await profile_status(db, created.id) == {"complete": False}


@pytest.mark.asyncio
async def test_unknown_keys_in_mka_profile_are_not_stored(mock_request, db, admin_user, org):
    with _signup_patches():
        created = await create_user(
            mock_request, db, admin_user,
            _body("p5", mka_profile={"majlis": "Zion", "extra_metadata": {"x": 1}, "is_backoffice_staff": True, "is_superadmin": True}),
            org.id,
        )
    user = (await db.execute(select(User).where(User.id == created.id))).scalars().first()
    assert user.is_backoffice_staff is False
    assert not user.extra_metadata  # None or {} — never the submitted blob


@pytest.mark.asyncio
async def test_org_less_signup_requires_and_stores_profile(mock_request, db, admin_user):
    with _signup_patches():
        with pytest.raises(HTTPException) as e:
            await create_user_without_org(mock_request, db, admin_user, _body("o1"))
        assert e.value.status_code == 422
        created = await create_user_without_org(
            mock_request, db, admin_user, _body("o2", mka_profile={"majlis": "Zion"}),
        )
    assert (await profile_status(db, created.id))["region"] == "Midwest"


@pytest.mark.asyncio
async def test_amc_race_after_user_commit_does_not_fail_signup(mock_request, db, admin_user, org):
    """Profile write 409s after the user row is committed: account stays, no error escapes."""
    real = HTTPException(status_code=409, detail="That AMC ID is already registered")
    with _signup_patches(), patch(
        "src.services.users.mka_profile.upsert_profile_with_claim", new=AsyncMock(side_effect=real)
    ):
        created = await create_user(
            mock_request, db, admin_user,
            _body("r1", mka_profile={"majlis": "Zion", "amc_id": "77"}), org.id,
        )
    from src.db.user_organizations import UserOrganization

    uid = created.id
    user = (await db.execute(select(User).where(User.id == uid))).scalars().first()
    assert user is not None
    link = (await db.execute(
        select(UserOrganization).where(
            UserOrganization.user_id == uid, UserOrganization.org_id == org.id
        )
    )).scalars().first()
    assert link is not None
    rows = (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == uid))).scalars().all()
    assert rows == []
    assert await profile_status(db, uid) == {"complete": False}


async def _seed_amc_holder(db, amc_id):
    """A different, already-registered user who owns `amc_id`."""
    from datetime import datetime

    from src.services.users.mka_profile import MkaProfileIn, upsert_profile

    holder = User(
        username="holder", first_name="H", last_name="O", email="holder@test.com",
        password="x", user_uuid="user_holder",
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(holder)
    await db.commit()
    await db.refresh(holder)
    await upsert_profile(db, holder.id, MkaProfileIn(majlis="Zion", amc_id=amc_id), actor="admin")


@pytest.mark.asyncio
async def test_signup_with_held_amc_keeps_account_org_link_and_saves_profile_without_amc(
    mock_request, db, admin_user, org
):
    from src.db.user_organizations import UserOrganization

    org_id = org.id  # the rollback expires fixture instances too; keep a plain id
    await _seed_amc_holder(db, "7777")
    with _signup_patches():
        created = await create_user(
            mock_request, db, admin_user,
            _body("r4", mka_profile={"majlis": "Zion", "amc_id": "7777"}), org_id,
        )
    assert created.email == "r4@test.com"
    assert created.user_uuid
    uid = created.id
    user = (await db.execute(select(User).where(User.id == uid))).scalars().first()
    assert user is not None and user.email == "r4@test.com"
    link = (await db.execute(
        select(UserOrganization).where(
            UserOrganization.user_id == uid, UserOrganization.org_id == org_id
        )
    )).scalars().first()
    assert link is not None
    # the held AMC is only a claim request: the profile is saved without it
    status = await profile_status(db, uid)
    assert (status["complete"], status["majlis"], status["amc_id"]) == (True, "Zion", None)


@pytest.mark.asyncio
async def test_signup_with_held_amc_without_org_saves_profile_without_amc(mock_request, db, admin_user):
    await _seed_amc_holder(db, "7778")
    with _signup_patches():
        created = await create_user_without_org(
            mock_request, db, admin_user,
            _body("r5", mka_profile={"majlis": "Zion", "amc_id": "7778"}),
        )
    assert created.email == "r5@test.com"
    uid = created.id
    # the held AMC is only a claim request: the profile is saved without it
    status = await profile_status(db, uid)
    assert (status["complete"], status["majlis"], status["amc_id"]) == (True, "Zion", None)


@pytest.mark.asyncio
async def test_non_409_error_saving_profile_still_propagates(mock_request, db, admin_user, org):
    with _signup_patches(), patch(
        "src.services.users.mka_profile.upsert_profile_with_claim",
        new=AsyncMock(side_effect=HTTPException(status_code=500, detail="boom")),
    ), pytest.raises(HTTPException) as e:
        await create_user(
            mock_request, db, admin_user, _body("r2", mka_profile={"majlis": "Zion"}), org.id,
        )
    assert e.value.status_code == 500


@pytest.mark.asyncio
async def test_invite_link_signup_without_profile_succeeds_and_is_incomplete(mock_request, db, admin_user, org):
    # POST /invite_links/signup (emailed link): treated like OAuth, the profile gate collects it later.
    with _signup_patches():
        created = await create_user(
            mock_request, db, admin_user, _body("il1"), org.id,
            signup_provider="invite_link", email_verified_by_link=True,
        )
    assert await profile_status(db, created.id) == {"complete": False}


@pytest.mark.asyncio
async def test_copied_invite_link_signup_without_profile_succeeds(mock_request, db, admin_user, org):
    with _signup_patches():
        created = await create_user_without_org(
            mock_request, db, admin_user, _body("il2"), invited_org_id=org.id,
        )
    assert await profile_status(db, created.id) == {"complete": False}
