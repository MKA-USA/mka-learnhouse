"""The roster owns AMC IDs: self never writes amc_id (it is only a claim request); admins may."""

from datetime import datetime

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.db.users import User
from src.routers import mka_profile as r
from src.services.users.mka_profile import MkaProfileIn, profile_status, upsert_profile

REQ = Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b"", "client": ("8.8.8.8", 1)})


async def _mk_user(db, n):
    u = User(
        username=f"amc{n}", first_name="U", last_name=str(n), email=f"amc{n}@test.com",
        password="x", user_uuid=f"user_amc{n}",
        creation_date=str(datetime.now()), update_date=str(datetime.now()),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    return u


@pytest.mark.asyncio
async def test_self_cannot_change_stored_amc(db):
    u = await _mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Seattle", amc_id="222"), actor="self")
    s = await profile_status(db, u.id)
    assert (s["amc_id"], s["majlis"]) == ("111", "Seattle")


@pytest.mark.asyncio
async def test_self_cannot_clear_stored_amc(db):
    u = await _mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id=None), actor="self")
    assert (await profile_status(db, u.id))["amc_id"] == "111"


@pytest.mark.asyncio
async def test_self_cannot_set_amc_even_when_none_stored(db):
    u = await _mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion"), actor="self")
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="333"), actor="self")
    assert (await profile_status(db, u.id))["amc_id"] is None


@pytest.mark.asyncio
async def test_admin_can_change_and_clear_amc(db):
    u = await _mk_user(db, 1)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion", amc_id="222"), actor="admin")
    assert (await profile_status(db, u.id))["amc_id"] == "222"
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Zion"), actor="admin")
    assert (await profile_status(db, u.id))["amc_id"] is None


@pytest.mark.asyncio
async def test_admin_amc_conflict_is_409(db):
    a, b = await _mk_user(db, 1), await _mk_user(db, 2)
    await upsert_profile(db, a.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    await upsert_profile(db, b.id, MkaProfileIn(majlis="Zion", amc_id="222"), actor="admin")
    with pytest.raises(HTTPException) as e:
        await upsert_profile(db, b.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    assert e.value.status_code == 409
    assert (await profile_status(db, b.id))["amc_id"] == "222"


@pytest.mark.asyncio
async def test_self_first_time_taken_amc_is_ignored_not_409(db):
    a, b = await _mk_user(db, 1), await _mk_user(db, 2)
    await upsert_profile(db, a.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="admin")
    # no 409 for self: the AMC is just ignored (a 409 would be an existence oracle)
    await upsert_profile(db, b.id, MkaProfileIn(majlis="Zion", amc_id="111"), actor="self")
    assert (await profile_status(db, b.id))["amc_id"] is None
    assert (await profile_status(db, a.id))["amc_id"] == "111"


@pytest.mark.asyncio
async def test_put_me_ignores_amc_but_admin_put_can_set(db, org, admin_user, regular_user):
    await r.api_put_me(
        body=MkaProfileIn(majlis="Zion", amc_id="111"), request=REQ, current_user=regular_user, db_session=db
    )
    out = await r.api_put_me(
        body=MkaProfileIn(majlis="Zion", amc_id="222"), request=REQ, current_user=regular_user, db_session=db
    )
    assert out["amc_id"] is None  # self never writes it
    out = await r.api_put_user(
        user_id=regular_user.id, org_id=org.id, body=MkaProfileIn(majlis="Zion", amc_id="222"),
        current_user=admin_user, db_session=db,
    )
    assert out["amc_id"] == "222"


@pytest.mark.asyncio
async def test_self_save_locks_the_linked_member_row(db, org):
    """CodeRabbit (PR 82): the self save reads the link status and then writes majlis/tanzeem; the member row is locked
    so a concurrent confirmation (which applies the roster values) cannot be overwritten afterwards."""
    from src.db.mka_member import MkaMember
    from src.tests.lock_spy import watch_row_locks

    u = await _mk_user(db, 70)
    db.add(MkaMember(org_id=org.id, sf_contact_id="003000000000070", user_id=u.id, link_status="provisional",
                     first_name="F", last_name="70", majlis="Dallas", region="Gulf", tanzeem="khuddam",
                     sf_status="Active", active=True))
    await db.commit()
    log = watch_row_locks(db)
    await upsert_profile(db, u.id, MkaProfileIn(majlis="Austin", tanzeem="khadim"), actor="self")
    assert any("mka_member" in e[1] for e in log)
