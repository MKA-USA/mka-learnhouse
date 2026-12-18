"""Contested provisional links vs the 30-day auto-confirm.

A self-claim whose surname matches links the roster row PROVISIONALLY and files a ``provisional_link`` claim for a
Qaid to confirm. If a second account with the same surname claims the same AMC ID, a ``contested_provisional``
claim is filed: two people are asserting the same roster identity and a human has to pick.

The provisional link also auto-confirms after 30 days (``member_queue.confirm_stale_provisional``), which runs
wherever the queue or a member report is read. Those two rules collide: if the 30 days elapse while the contest is
still undecided, the timer decides the identity dispute in favour of whoever claimed first — silently, with no
human, and the rival's claim is superseded rather than answered.

The tests below assert the secure invariant (an open contest blocks the automatic confirmation, and only a Qaid
decision resolves it). The positive controls show the timer still works when nobody is contesting, so a green
control plus a red invariant is the finding, not a broken fixture.
"""

from datetime import timedelta


from src.db.mka_member import utcnow
from src.services.mka import member_queue
from src.tests.security_mka.conftest import (
    audits, members, mk_user, pending_claim, reload,
)

REPORT = "/report?org_slug={slug}&course_uuid={uuid}"


async def provisional(db, world, key="dallas", *, days_overdue=1, surname="Zebraquill", uid=600):
    """A roster row provisionally linked to its claimant, with the claimant's own ``provisional_link`` claim —
    the state a self-claim leaves behind — already past its 30 days."""
    holder = await mk_user(db, world.org.id, uid, surname)
    row = world.row(key)
    row.user_id, row.link_status, row.claim_method = holder.id, "provisional", "signup_amc"
    row.owner_notice = "sent"  # the ownership email reached the roster address (M2)
    row.provisional_until = utcnow() - timedelta(days=days_overdue)
    await db.commit()
    holder_claim = await pending_claim(db, row, holder.id, reason="provisional_link")
    return holder, holder_claim


async def contest(db, world, row, surname="Zebraquill", uid=601, reason="contested_provisional"):
    """A second account disputing the same roster identity."""
    rival = await mk_user(db, world.org.id, uid, surname)
    return rival, await pending_claim(db, row, rival.id, reason=reason)


async def test_auto_confirm_does_not_confirm_while_a_contest_is_pending(db, world):
    holder, holder_claim = await provisional(db, world)
    rival, rival_claim = await contest(db, world, world.row("dallas"))

    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 0

    row = await reload(db, world.row("dallas"))
    assert (row.user_id, row.link_status) == (holder.id, "provisional"), "the contested link was auto-confirmed"
    assert row.provisional_until is not None
    assert (await reload(db, holder_claim)).status == "pending"
    assert (await reload(db, rival_claim)).status == "pending", "the rival's open contest was closed by a timer"
    assert await audits(db, "auto_confirmed") == []


async def test_reading_the_queue_does_not_auto_confirm_a_contested_link(db, world):
    holder, holder_claim = await provisional(db, world)
    rival, rival_claim = await contest(db, world, world.row("dallas"))

    r = await members(db, world.admin.id, "get", f"?org_slug={world.org.slug}&state=pending")
    assert r.status_code == 200, r.text

    row = await reload(db, world.row("dallas"))
    assert row.link_status == "provisional", "a queue read confirmed the contested link"
    assert (await reload(db, rival_claim)).status == "pending"
    assert (await reload(db, holder_claim)).status == "pending"
    assert await audits(db, "auto_confirmed") == []
    # both sides of the contest are still waiting for the Qaid
    reasons = sorted(item["claim"]["reason"] for item in r.json() if item["id"] == world.mid("dallas"))
    assert reasons == ["contested_provisional", "provisional_link"]


async def test_reading_a_report_does_not_auto_confirm_a_contested_link(db, world):
    holder, _holder_claim = await provisional(db, world)
    rival, rival_claim = await contest(db, world, world.row("dallas"))

    # a department Mohtamim: report scope, and no authority to decide a claim at all
    r = await members(db, world.uid("mohtamim_tabligh"), "get",
                      REPORT.format(slug=world.org.slug, uuid="course_sec_tabligh"))
    assert r.status_code == 200, r.text

    assert (await reload(db, world.row("dallas"))).link_status == "provisional"
    assert (await reload(db, rival_claim)).status == "pending"
    assert await audits(db, "auto_confirmed") == []
    assert r.json()["rollup"]["overall"]["unconfirmed"] == 1  # still counted as an unconfirmed link


# ---------------------------------------------------------------------------
# positive controls: the timer and the human path both still work
# ---------------------------------------------------------------------------

async def test_auto_confirm_still_confirms_an_uncontested_link(db, world):
    """Control: with no open contest the 30 days do harden the link, so the xfail above is the contest check and
    not a timer that never fires."""
    holder, holder_claim = await provisional(db, world)
    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 1
    row = await reload(db, world.row("dallas"))
    assert (row.user_id, row.link_status, row.provisional_until) == (holder.id, "confirmed", None)
    reloaded = await reload(db, holder_claim)
    assert (reloaded.status, reloaded.reason, reloaded.decided_by) == ("approved", "auto_confirmed", None)
    assert [a.member_id for a in await audits(db, "auto_confirmed")] == [world.mid("dallas")]
    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 0  # idempotent


async def test_auto_confirm_still_confirms_once_a_contest_is_closed(db, world):
    """Control: a contest that a Qaid already answered does not block the timer."""
    holder, holder_claim = await provisional(db, world)
    rival, rival_claim = await contest(db, world, world.row("dallas"))
    rejected = await members(db, world.uid("qaid_dallas"), "post", f"/claims/{rival_claim.id}/reject",
                             json={"reason": "not the same person"})
    assert rejected.status_code == 200, rejected.text
    assert (await reload(db, rival_claim)).status == "rejected"

    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 1
    assert (await reload(db, world.row("dallas"))).link_status == "confirmed"
    assert (await reload(db, holder_claim)).status == "approved"


async def test_a_qaid_decision_resolves_a_contest_and_the_timer_is_not_needed(db, world):
    """The intended path: the Qaid picks. Approving the contested claim swaps the holder out; approving the
    holder's own claim confirms it and supersedes the rival. Either way a human decided."""
    holder, holder_claim = await provisional(db, world)
    rival, rival_claim = await contest(db, world, world.row("dallas"))
    r = await members(db, world.uid("qaid_dallas"), "post", f"/claims/{rival_claim.id}/approve")
    assert r.status_code == 200, r.text
    row = await reload(db, world.row("dallas"))
    assert (row.user_id, row.link_status, row.claim_method) == (rival.id, "confirmed", "qaid_approved")
    assert (await reload(db, rival_claim)).status == "approved"
    assert (await reload(db, holder_claim)).status == "superseded"
    assert await member_queue.confirm_stale_provisional(db, world.org.id) == 0  # nothing left to confirm


async def test_a_contest_only_blocks_the_member_it_is_about(db, world):
    """An open contest on one row must not freeze the whole org's timer."""
    await provisional(db, world, "dallas")
    await contest(db, world, world.row("dallas"))
    other_holder, other_claim = await provisional(db, world, "austin", surname="Yarrowmint", uid=610)

    await member_queue.confirm_stale_provisional(db, world.org.id)

    assert (await reload(db, world.row("dallas"))).link_status == "provisional"  # contested: untouched
    austin = await reload(db, world.row("austin"))
    assert (austin.user_id, austin.link_status) == (other_holder.id, "confirmed")  # uncontested: confirmed
    assert (await reload(db, other_claim)).status == "approved"  # and its own claim is approved with it
