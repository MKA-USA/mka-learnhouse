"""MKA fork: the "N membership claims waiting for you" line of the weekly digest (Task 6)."""

from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, utcnow
from src.services.mka.compliance_scope import Scope
from src.services.mka.member_claim import _add_pending
from src.services.mka.automation_templates import render_digest
from src.tests.routers.mka_compliance_world import add_attributes, add_user
from src.tests.services.mka.test_automation_reminders import (  # noqa: F401  (fixtures)
    env, go, on, test_mode, transport, utc, world,
)

SCOPE_PATCH = "src.services.mka.member_queue.resolve_scope"


async def member(db, org, n, region):
    m = MkaMember(org_id=org.id, sf_contact_id=f"003{n:015d}", first_name="F", last_name="L", majlis="Dallas",  # a real majlis: confirming now writes the profile region
                  region=region, tanzeem="khuddam", sf_status="Active", active=True)
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def claim(db, org, m, uid, age_days=0):
    assert await _add_pending(db, org_id=org.id, member_id=m.id, user_id=uid, source="signup_amc", reason="x")
    await db.commit()
    if age_days:
        c = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == m.id))).scalars().one()
        c.created_at = utcnow() - timedelta(days=age_days)
        await db.commit()


def scopes_for(org, by_uid):
    async def fake(request, user, org_id, org_slug, db):
        return by_uid.get(user.id) or Scope("none", org_id, "none", user.id)
    return fake


async def test_digest_includes_pending_count(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    qaid_uid, head_uid, claimant = 90, 91, 92  # the recipients need accounts (the world has none for them)
    await add_user(db, org.id, qaid_uid, "rq.ne@example.invalid")
    await add_user(db, org.id, head_uid, "head.tabligh@example.invalid")
    await add_user(db, org.id, claimant, "claimant@example.invalid")
    for uid, email in ((qaid_uid, "rq.ne@example.invalid"), (head_uid, "head.tabligh@example.invalid")):
        await add_attributes(db, uid, email)  # digest recipients are matched by a PROVEN address
    ne1, ne2, sw = await member(db, org, 1, "Northeast"), await member(db, org, 2, "Northeast"), await member(db, org, 3, "Southwest")
    stale = await member(db, org, 4, "Northeast")
    await claim(db, org, ne1, claimant)
    await claim(db, org, ne2, claimant)
    await claim(db, org, sw, claimant)
    await claim(db, org, stale, claimant, age_days=61)  # expired: never counted
    scopes = {qaid_uid: Scope("filtered", org.id, "attribute_filter", qaid_uid, filter_field="region", filter_value="Northeast"),
              head_uid: Scope("filtered", org.id, "attribute_filter", head_uid, filter_field="department", filter_value="tabligh")}
    with patch(SCOPE_PATCH, side_effect=scopes_for(org, scopes)):
        await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    qaid_mail = next(c for c in transport.calls if "rq.ne@example.invalid" in c["subject"])
    head_mail = next(c for c in transport.calls if "head.tabligh@example.invalid" in c["subject"])
    assert "2 membership claims waiting for you" in qaid_mail["body"]
    assert "membership claims" not in head_mail["body"]  # a department Mohtamim manages no members


async def test_digest_has_no_line_without_claims(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    assert transport.calls and all("membership claim" not in c["body"] for c in transport.calls)


def test_render_digest_line_only_when_positive():
    base = dict(addressee="Qaid", cycle_label="2026-27", scope_label="Northeast region",
                counts={"attested": 1, "overdue": 0}, needs_nudge=["Nazim Tabligh, Boston"], url="https://x.example.invalid")
    assert "membership claims waiting for you" not in render_digest(**base).html
    assert "membership claims waiting for you" not in render_digest(**base, claims_waiting=0).text
    out = render_digest(**base, claims_waiting=3)
    assert "3 membership claims waiting for you" in out.html and "3 membership claims waiting for you" in out.text
    one = render_digest(**base, claims_waiting=1)
    assert "1 membership claim waiting for you" in one.text and "1 membership claims" not in one.text


async def test_digest_line_with_the_real_scope_resolver(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    """resolve_scope unpatched: a regional Qaid with a proven address and the Northeast attributes."""
    qaid_uid, claimant = 95, 96
    await add_user(db, org.id, qaid_uid, "rq.ne@example.invalid")
    await add_user(db, org.id, claimant, "claimant@example.invalid")
    await add_attributes(db, qaid_uid, "rq.ne@example.invalid", level="regional", role="regional_qaid",
                         region="Northeast", role_title="Regional Qaid")
    ne, sw = await member(db, org, 1, "Northeast"), await member(db, org, 2, "Southwest")
    await claim(db, org, ne, claimant)
    await claim(db, org, sw, claimant)
    await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    mail = next(c for c in transport.calls if "rq.ne@example.invalid" in c["subject"])
    assert "1 membership claim waiting for you" in mail["body"]


# --- majlis Qaideen: the claims line only ------------------------------------------------------------------------


MAJLIS_QAID = "mq.albany@example.invalid"


async def add_majlis_qaid(db, org, uid=93):
    from src.db.mka_compliance import MkaComplianceCycle, MkaComplianceExpected

    cycle = (await db.execute(select(MkaComplianceCycle).where(MkaComplianceCycle.org_id == org.id))).scalars().first()
    db.add(MkaComplianceExpected(org_id=org.id, cycle_id=cycle.id, email=MAJLIS_QAID, department="", level="local",
                                 majlis="Albany", region="Northeast", role_title="Qaid", person_name="Mo Qaid"))
    await add_user(db, org.id, uid, MAJLIS_QAID)
    await add_attributes(db, uid, MAJLIS_QAID)
    await db.commit()
    return uid


def majlis_scope(org, uid):
    return Scope("filtered", org.id, "attribute_filter", uid, filter_field="majlis", filter_value="Albany")


async def test_majlis_qaid_gets_only_the_claims_line_when_claims_wait(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    uid, claimant = await add_majlis_qaid(db, org), 94
    await add_user(db, org.id, claimant, "claimant2@example.invalid")
    m1, m2 = await member(db, org, 1, "Northeast"), await member(db, org, 2, "Northeast")
    for m in (m1, m2):
        m.majlis = "Albany"
    await db.commit()
    await claim(db, org, m1, claimant)
    await claim(db, org, m2, claimant)
    with patch(SCOPE_PATCH, side_effect=scopes_for(org, {uid: majlis_scope(org, uid)})):
        rep = await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    assert rep["digest"]["sent"] == 3  # the two existing recipients are unchanged, plus the majlis Qaid
    mail = next(c for c in transport.calls if MAJLIS_QAID in c["subject"])
    body = mail["body"]
    assert "2 membership claims waiting for you" in body
    assert "/dash/compliance/members" in body  # the line links to the members page
    for compliance_section in ("Signed off", "In progress", "Not started", "Overdue", "Still to follow up"):
        assert compliance_section not in body
    assert "compliance update" not in mail["subject"].lower()


async def test_majlis_qaid_with_no_claims_gets_nothing(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    uid = await add_majlis_qaid(db, org)
    with patch(SCOPE_PATCH, side_effect=scopes_for(org, {uid: majlis_scope(org, uid)})):
        rep = await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    assert rep["digest"]["sent"] == 2 and rep["digest"]["skipped_nothing_outstanding"] == 1  # nothing for the majlis Qaid
    assert not any(MAJLIS_QAID in c["subject"] for c in transport.calls)


async def test_majlis_qaid_digest_is_once_per_week(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    uid, claimant = await add_majlis_qaid(db, org), 94
    await add_user(db, org.id, claimant, "claimant2@example.invalid")
    m = await member(db, org, 1, "Northeast")
    m.majlis = "Albany"
    await db.commit()
    await claim(db, org, m, claimant)
    with patch(SCOPE_PATCH, side_effect=scopes_for(org, {uid: majlis_scope(org, uid)})):
        await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
        again = await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    assert again["digest"]["sent"] == 0
    assert sum(MAJLIS_QAID in c["subject"] for c in transport.calls) == 1


async def test_claim_count_error_rolls_back_to_a_savepoint_and_counts_zero(db, org):
    """F7: a failing scope lookup must not poison the session (on Postgres an aborted transaction rejects every later
    statement): its own writes are discarded, the caller's earlier work and the session survive."""
    from src.services.mka.member_queue import claims_waiting_for

    m = await member(db, org, 1, "Northeast")
    org_id = org.id

    async def broken(request, user, oid, slug, session):
        session.add(MkaMemberAudit(org_id=org_id, action="inside_failed_lookup"))
        await session.flush()
        raise RuntimeError("scope lookup failed")

    db.add(MkaMemberAudit(org_id=org_id, action="before_the_lookup"))
    await db.flush()
    with patch(SCOPE_PATCH, side_effect=broken):
        assert await claims_waiting_for(db, org_id, 77, [m]) == 0
    await db.commit()
    actions = {a.action for a in (await db.execute(select(MkaMemberAudit))).scalars().all()}
    assert actions == {"before_the_lookup"}


async def test_a_digest_dry_run_does_not_auto_confirm_stale_provisional_links(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    holder = 95
    await add_user(db, org.id, holder, "holder@example.invalid")
    m = await member(db, org, 1, "Northeast")
    m.user_id, m.link_status, m.owner_notice = holder, "provisional", "sent"  # owner told (M2)
    m.provisional_until = utcnow() - timedelta(days=1)  # past its 30 days
    await db.commit()
    member_id = m.id
    await go(db, utc(2026, 11, 16), org, dry_run=True, kind="digest")
    assert (await db.get(MkaMember, member_id, populate_existing=True)).link_status == "provisional"
    await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")  # a real run still confirms it
    assert (await db.get(MkaMember, member_id, populate_existing=True)).link_status == "confirmed"


def test_claims_only_digest_without_a_claims_url_still_renders_a_labelled_link():
    mail = render_digest(addressee="Qaid", cycle_label="2026-27", scope_label="Albany", counts={}, needs_nudge=[],
                         url="https://x.example.invalid/compliance", claims_waiting=2, claims_only=True)
    assert 'href="https://x.example.invalid/compliance">Review membership claims</a>' in mail.html
    assert "Review membership claims: https://x.example.invalid/compliance" in mail.text


async def test_the_digest_expires_an_old_contest_on_an_unlinked_member_before_counting(db, org, world, transport, on, test_mode):  # noqa: F811  (pytest fixture imported from another test module)
    claimant = 96
    await add_user(db, org.id, claimant, "contester@example.invalid")
    m = await member(db, org, 1, "Northeast")  # no longer provisionally linked to anybody
    assert await _add_pending(db, org_id=org.id, member_id=m.id, user_id=claimant, source="signup_amc", reason="contested_provisional")
    await db.commit()
    c = (await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == m.id))).scalars().one()
    c.created_at = utcnow() - timedelta(days=70)
    await db.commit()
    claim_id = c.id
    await go(db, utc(2026, 11, 16), org, dry_run=False, kind="digest")
    assert (await db.get(MkaMemberClaim, claim_id, populate_existing=True)).status == "expired"
