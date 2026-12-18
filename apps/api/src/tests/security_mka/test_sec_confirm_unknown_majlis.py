"""R2-I1: a stored roster majlis the code no longer maps must not break confirmations or the reads that run the
30-day auto-confirm. The confirmation succeeds, the profile keeps its majlis/region, and the Qaid gets an audit row.
Synthetic data only."""

from unittest.mock import patch

from sqlalchemy import select

from src.db.mka_member import MkaMember
from src.db.mka_user_profile import MkaUserProfile
from src.services.mka import member_link, member_queue
from src.tests.security_mka.conftest import audits, members, reload
from src.tests.security_mka.test_sec_contest_autoconfirm import REPORT, provisional

UNMAPPED = "Atlantis"  # not in MAJLIS_TO_REGION


async def profile(db, uid, majlis="Boston", region="Northeast"):
    db.add(MkaUserProfile(user_id=uid, majlis=majlis, region=region, created_at="x", updated_at="x"))
    await db.commit()


async def stored(db, uid):
    return (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == uid)
                             .execution_options(populate_existing=True))).scalars().one()


async def bad_and_good(db, world):
    bad, _ = await provisional(db, world, "dallas", uid=700)
    good, _ = await provisional(db, world, "austin", uid=701, surname="Yarrowmint")
    await profile(db, bad.id)
    row = world.row("dallas")
    row.majlis, row.amc_id = UNMAPPED, "7777001"
    await db.commit()
    return bad.id, good.id


async def test_the_batch_confirms_both_and_the_bad_row_keeps_its_old_region(db, world):
    bad, good = await bad_and_good(db, world)
    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 2
    assert (await reload(db, world.row("dallas"))).link_status == "confirmed"
    assert (await reload(db, world.row("austin"))).link_status == "confirmed"
    p = await stored(db, bad)
    assert (p.majlis, p.region, p.amc_id) == ("Boston", "Northeast", "7777001")  # AMC lands, majlis/region kept
    assert (await stored(db, good)).majlis == "Austin"
    assert [a.member_id for a in await audits(db, "confirm_unknown_majlis")] == [world.mid("dallas")]


async def test_a_row_that_fails_for_any_other_reason_is_skipped_and_the_rest_still_confirm(db, world):
    bad, good = await bad_and_good(db, world)
    real = member_link.apply_confirmed_values
    bad_member, good_member = world.mid("dallas"), world.mid("austin")

    async def flaky(session, member_id, actor=None):
        if member_id == bad_member:
            raise RuntimeError("boom")
        return await real(session, member_id, actor)

    with patch("src.services.mka.member_queue.apply_confirmed_values", flaky):
        assert await member_queue.confirm_stale_provisional(db, world.org.id) == 1
    assert (await db.get(MkaMember, bad_member, populate_existing=True)).link_status == "provisional"  # retried next time
    assert (await db.get(MkaMember, good_member, populate_existing=True)).link_status == "confirmed"
    assert [a.member_id for a in await audits(db, "auto_confirm_failed")] == [bad_member]


async def test_the_safe_wrapper_never_raises_on_a_non_database_error(db, world):
    await bad_and_good(db, world)
    with patch("src.services.mka.member_queue.confirm_stale_provisional", side_effect=RuntimeError("boom")):
        assert await member_queue.confirm_stale_provisional_safely(db, world.org.id) == 0


async def test_report_and_queue_still_answer_200_with_an_unmapped_majlis(db, world):
    await bad_and_good(db, world)
    r = await members(db, world.admin.id, "get", REPORT.format(slug=world.org.slug, uuid="course_sec_tabligh"))
    assert r.status_code == 200, r.text
    q = await members(db, world.admin.id, "get", f"?org_slug={world.org.slug}&state=pending")
    assert q.status_code == 200, q.text


async def test_a_qaid_confirm_of_an_unmapped_majlis_succeeds(db, world):
    holder, claim = await provisional(db, world, "dallas", uid=702)
    await profile(db, holder.id)
    row = world.row("dallas")
    row.majlis = UNMAPPED
    await db.commit()
    assert await member_queue.confirm_provisional(
        db, claim_id=claim.id, member_id=world.mid("dallas"), org_id=world.org.id, claimant=holder.id, actor=world.admin.id
    ) is True
    assert (await reload(db, world.row("dallas"))).link_status == "confirmed"
    assert (await stored(db, holder.id)).region == "Northeast"
