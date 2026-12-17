"""MKA fork: the "N membership claims waiting for you" line of the weekly digest (Task 6)."""

from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import select

from src.db.mka_member import MkaMember, MkaMemberClaim, utcnow
from src.services.mka.compliance_scope import Scope
from src.services.mka.member_claim import _add_pending
from src.services.mka.automation_templates import render_digest
from src.tests.routers.mka_compliance_world import add_attributes, add_user
from src.tests.services.mka.test_automation_reminders import (  # noqa: F401  (fixtures)
    env, go, on, test_mode, transport, utc, world,
)

SCOPE_PATCH = "src.services.mka.member_queue.resolve_scope"


async def member(db, org, n, region):
    m = MkaMember(org_id=org.id, sf_contact_id=f"003{n:015d}", first_name="F", last_name="L", majlis=f"M{n}",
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


async def test_digest_includes_pending_count(db, org, world, transport, on, test_mode):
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


async def test_digest_has_no_line_without_claims(db, org, world, transport, on, test_mode):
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


async def test_digest_line_with_the_real_scope_resolver(db, org, world, transport, on, test_mode):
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
