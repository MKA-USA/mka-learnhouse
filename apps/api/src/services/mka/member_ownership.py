"""MKA fork: roster-email ownership proof (decided 2026-12-17).

When an account self-claims a roster member whose ``sf_email`` differs from the account email, the account is
linked PROVISIONALLY and one email goes to the roster address: "An Ilm account was linked to your MKA membership."
with a "Yes, this is me" button and a "This wasn't me" link. The inbox is the proof, so the two public endpoints need
no login:

* confirm -> the link becomes confirmed, the claim is approved (``email_confirmed``), audit ``ownership_confirmed``.
  EXCEPT on a CONTESTED claim (an open dispute, a last-name mismatch hold, or more than one pending claimant): the
  owner's "yes" is only RECORDED (audit ``ownership_confirm_recorded``, answer ``recorded``); the link stays
  provisional and every claim stays in the Qaid queue, so one click can never close a dispute (security review M1);
* reject  -> the link is removed, the claim is rejected (``owner_rejected``: the account can never self-claim this
  member again, an admin link still works), audit ``ownership_rejected``; the majlis digest lists the member as
  "flagged" (:func:`member_queue.flagged_members`).

Tokens are HMAC-signed with ``MKA_MEMBER_CLAIM_SECRET`` like Qaid claim links (``member_claim_token``) but live in
their own table: bound to (member, account, ``claim_epoch``), carry an ``action``, single use, 30 days. Confirming
or rejecting burns BOTH tokens of the pair. A GET never changes anything (link scanners); the page POSTs. An invalid,
used, expired or stale token always answers the same way. The email carries no AMC ID and no full account email: it names the linked account only by a masked email and the
first-name initial, so the owner can recognise it (M1). Tokens
and signatures are never logged. At most one email per member per 24 hours.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from datetime import timedelta
from typing import Optional

from fastapi import Request
from sqlalchemy import update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaim, MkaMemberOwnershipToken, OWNERSHIP_ACTIONS, utcnow
from src.db.organizations import Organization
from src.db.users import User
from src.security.org_auth import get_user_org
from src.services.email import pipeline as email_pipeline
from src.services.email.utils import get_org_signup_base_url
from src.services.mka import automation_config as cfg
from src.services.mka.automation_send import _is_suppressed
from src.services.mka.automation_templates import _esc, _plain, _url
from src.services.mka.member_claim_token import ClaimSecretMissing, _b64, _secret, _ts, _unb64
from src.services.mka.member_link import _proven_users, apply_confirmed_values, audit, resync_groups, unlink_in_transaction
from src.services.security.mka_signup_guard import mka_rate_limit_bucket
from src.services.security.rate_limiting import check_rate_limit

logger = logging.getLogger(__name__)

TOKEN_TTL = timedelta(days=30)
EMAIL_INTERVAL = timedelta(hours=24)  # one ownership email per member per this long
IP_LIMIT_PER_HOUR = 60
IP_WINDOW_SECONDS = 60 * 60
PAGE_PATH = "/mka/ownership"
# "Yes, this is me" only makes sense while the link is provisional; "This wasn't me" keeps working for the token's whole
# life, even after a Qaid confirm or the auto-confirm (the tokens exist only for links made with a roster email that
# differs from the account's, and are bound to the member, the account and ``claim_epoch``).
_STATUSES = {"confirm": ("provisional",), "reject": ("provisional", "confirmed")}


def _sign(secret: bytes, action: str, jti: str, member_id: int, user_id: int, epoch: int, exp: int) -> bytes:
    return hmac.new(secret, f"own|{action}|{jti}|{member_id}|{user_id}|{epoch}|{exp}".encode(), hashlib.sha256).digest()


_INT64_MAX = 2**63 - 1


def _parse(token: str) -> Optional[tuple[str, str, int, int, int, int]]:
    """Signature-valid ``(action, jti, member_id, user_id, epoch, exp)`` or ``None`` for anything malformed."""
    try:
        secret = _secret()
        body, sig = token.split(".")
        p = json.loads(_unb64(body))
        action, jti, member_id, user_id, epoch, exp = p["a"], p["j"], p["m"], p["u"], p["e"], p["x"]
        if action not in OWNERSHIP_ACTIONS or not isinstance(jti, str):
            return None
        if any(type(v) is not int for v in (member_id, user_id, epoch, exp)):
            return None
        if not (0 < member_id <= _INT64_MAX and 0 < user_id <= _INT64_MAX and 0 <= epoch <= _INT64_MAX and 0 <= exp <= _INT64_MAX):
            return None  # signature-valid but outside the database integer range
        if not hmac.compare_digest(_unb64(sig), _sign(secret, action, jti, member_id, user_id, epoch, exp)):
            return None
        return action, jti, member_id, user_id, epoch, exp
    except ClaimSecretMissing:
        logger.warning("MKA ownership link refused: secret not configured")
        return None
    except Exception:  # noqa: BLE001 - any malformed token is simply invalid
        return None


def ip_limited(ip: Optional[str]) -> bool:
    """True when this client IP made too many ownership attempts (fails CLOSED: a limiter error limits)."""
    if not ip or ip == "unknown":
        return False
    try:
        allowed, _n, _r = check_rate_limit(
            key=f"mka_ownership:ip:{mka_rate_limit_bucket(ip)}", max_attempts=IP_LIMIT_PER_HOUR, window_seconds=IP_WINDOW_SECONDS
        )
        return not allowed
    except Exception:  # noqa: BLE001
        logger.warning("MKA ownership rate limit unavailable (failing closed)", exc_info=True)
        return True


# --- sending ------------------------------------------------------------------------------------------------------


def mask_address(address: str) -> str:
    """``j***@g***.com``: enough to tell test mails apart, never the real address (test-redirect subjects and notes)."""
    local, _, domain = (address or "").strip().partition("@")
    host, dot, tld = domain.rpartition(".")
    if not local or not domain:
        return "***"
    return f"{local[0]}***@{(host[:1] + '***') if host else '***'}{dot}{tld}"


def account_hint(user) -> tuple[str, str]:
    """``(masked email, first-name initial)`` of the linked account: enough for the roster owner to recognise it,
    never the full email or the username. The initial is ``""`` when the account has no first name."""
    masked = mask_address(getattr(user, "email", "") or "")
    initial = (getattr(user, "first_name", "") or "").strip()[:1].upper()
    return masked, initial


def _account_line(masked_email: str, initial: str) -> str:
    who = f"The linked account is {masked_email}"
    return f"{who} (first name starting with {initial})." if initial else f"{who}."


def render_ownership_email(
    *, first_name: str, confirm_url: str, reject_url: str, test_note: Optional[str] = None,
    account_email: str = "", account_initial: str = "",
) -> tuple[str, str, str]:
    """``(subject, html, text)``. No AMC ID, no full account email, no other personal data: the first name, and the
    linked account as a masked email plus first-name initial. ``test_note`` (test-recipient redirect only) is shown
    first; the caller then passes inert, token-free links."""
    who = _plain(first_name)
    confirm_url, reject_url = _url(confirm_url), _url(reject_url)
    hello = f"Hello {who}," if who else "Hello,"
    line = "An Ilm account was linked to your MKA membership."
    account = _account_line(_plain(account_email), _plain(account_initial)) if account_email else ""
    ask = "If this was you, please confirm it. If it was not you, tell us and we will remove the link."
    subject = "An Ilm account was linked to your MKA membership"
    html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5;color:#222;max-width:560px">'
        + (f'<p style="margin:0 0 12px;padding:8px;background:#fff3cd">{_esc(test_note)}</p>' if test_note else "")
        + f'<p style="margin:0 0 12px">{_esc(hello)}</p>'
        f'<p style="margin:0 0 12px">{_esc(line)}</p>'
        + (f'<p style="margin:0 0 12px"><b>{_esc(account)}</b></p>' if account else "")
        + f'<p style="margin:0 0 16px">{_esc(ask)}</p>'
        f'<p style="margin:0 0 16px"><a href="{_esc(confirm_url)}" style="display:inline-block;padding:10px 18px;'
        'background:#1f6f43;color:#fff;text-decoration:none;border-radius:6px">Yes, this is me</a></p>'
        f'<p style="margin:0 0 12px"><a href="{_esc(reject_url)}">This wasn\'t me</a></p>'
        '<p style="margin:16px 0 0;color:#666;font-size:12px">This is an automatic notice from MKA USA.</p></div>'
    )
    text = "\n\n".join(
        ([test_note] if test_note else []) + [hello, line] + ([account] if account else []) + [ask, f"Yes, this is me: {confirm_url}", f"This wasn't me: {reject_url}", "This is an automatic notice from MKA USA."]
    ) + "\n"
    return subject, html, text


async def _email_recently_sent(db: AsyncSession, member_id: int) -> bool:
    return (
        await db.execute(
            select(MkaMemberOwnershipToken.jti).where(
                MkaMemberOwnershipToken.member_id == member_id,
                MkaMemberOwnershipToken.issued_at >= utcnow() - EMAIL_INTERVAL,  # type: ignore[arg-type]
            )
        )
    ).first() is not None


def _mint(secret: bytes, member: MkaMember, user_id: int, action: str, now) -> tuple[str, MkaMemberOwnershipToken]:
    jti = secrets.token_urlsafe(16)
    expires_at = now + TOKEN_TTL
    exp = _ts(expires_at)
    epoch = int(member.claim_epoch)
    payload = {"a": action, "j": jti, "m": member.id, "u": user_id, "e": epoch, "x": exp}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(_sign(secret, action, jti, int(member.id), user_id, epoch, exp))  # type: ignore[arg-type]
    row = MkaMemberOwnershipToken(
        jti=jti, member_id=int(member.id), user_id=user_id, claim_epoch=epoch, action=action, issued_at=now, expires_at=expires_at,  # type: ignore[arg-type]
    )
    return f"{body}.{sig}", row


async def send_ownership_email(db: AsyncSession, request: Optional[Request], member_id: int, user_id: int) -> bool:
    """Mail the roster address of a provisionally linked member (once per 24 hours). True when a mail was handed to
    the transport. Never raises for expected conditions (no secret, no address, suppressed, rate limited); the caller
    treats an exception as "not sent". Uses the app's transactional delivery seam (``email.pipeline``) with the
    automation test-recipient redirect."""
    member = (
        await db.execute(select(MkaMember).where(MkaMember.id == member_id).execution_options(populate_existing=True))
    ).scalars().first()
    if member is None or not member.active or member.user_id != user_id or member.link_status != "provisional":
        return False
    address = (member.sf_email or "").strip().lower()
    if not address or not cfg.valid_address(address) or _is_suppressed(address):
        return False
    try:
        secret = _secret()
    except ClaimSecretMissing:
        logger.warning("MKA ownership email not sent for member %s: MKA_MEMBER_CLAIM_SECRET is not configured", member_id)
        return False
    if await _email_recently_sent(db, member_id):
        await audit(
            db, org_id=member.org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
            action="ownership_email_skipped", reason="sent within 24 hours",
        )
        await db.commit()
        return False
    try:
        redirect = cfg.test_recipient()
    except cfg.InvalidTestRecipient:
        logger.error("MKA ownership email refused: MKA_AUTOMATION_TEST_RECIPIENT is set but invalid")
        return False

    org = await db.get(Organization, member.org_id)
    account = await db.get(User, user_id)
    if org is None or account is None:
        return False
    account_email, account_initial = account_hint(account)
    base = (await get_org_signup_base_url(org.slug, request, db_session=db, org_id=org.id)).rstrip("/")
    now = utcnow()
    confirm_token, confirm_row = _mint(secret, member, user_id, "confirm", now)
    reject_token, reject_row = _mint(secret, member, user_id, "reject", now)
    org_id, org_name, first_name = int(member.org_id), org.name, member.first_name  # type: ignore[arg-type]
    db.add_all([confirm_row, reject_row])
    if member.provisional_until is not None and member.provisional_until < confirm_row.expires_at:
        # The clock must not harden the link before the owner's links expire (token and link both last 30 days; the
        # tokens are minted a moment later).
        await db.execute(
            update(MkaMember)
            .where(MkaMember.id == member_id, MkaMember.user_id == user_id, MkaMember.link_status == "provisional")  # type: ignore[arg-type]
            .values(provisional_until=confirm_row.expires_at)
        )
    await db.commit()  # the tokens exist (and the rate limit holds) before the mail leaves

    if redirect:
        # A test-redirected mail must carry neither the real recipient address nor a live token: the links are inert
        # (the minted tokens exist only to hold the 24-hour limit and are never revealed).
        masked = mask_address(address)
        subject, html_body, text_body = render_ownership_email(
            first_name=first_name,
            confirm_url=f"{base}{PAGE_PATH}?test_redirect=1",
            reject_url=f"{base}{PAGE_PATH}?test_redirect=1",
            test_note=f"TEST REDIRECT: this notice would have gone to {masked}. The links below are inert.",
            account_email=account_email, account_initial=account_initial,
        )
        subject = f"[TEST -> {masked}] {subject}"
    else:
        subject, html_body, text_body = render_ownership_email(
            first_name=first_name,
            confirm_url=f"{base}{PAGE_PATH}?action=confirm&token={confirm_token}",
            reject_url=f"{base}{PAGE_PATH}?action=reject&token={reject_token}",
            account_email=account_email, account_initial=account_initial,
        )
    to = redirect or address
    try:
        await asyncio.to_thread(
            lambda: email_pipeline.deliver_message(to=to, subject=subject, body=html_body, text=text_body, sender_name=org_name)
        )
    except Exception as exc:  # noqa: BLE001 - never leak the message; free the rate limit so a retry can happen
        logger.warning("MKA ownership email failed for member %s (%s)", member_id, type(exc).__name__)
        await db.rollback()
        for row in (confirm_row, reject_row):
            stale = await db.get(MkaMemberOwnershipToken, row.jti)
            if stale is not None:
                await db.delete(stale)
        await db.commit()
        return False
    # Round 4: ``owner_notice`` flips to 'sent' only for THIS link (holder + epoch + still provisional); the audit row
    # stays as the record. A crash before this point leaves 'required': the link never auto-confirms. A message that
    # went to the automation TEST recipient never reached the roster owner: it is audited as a test delivery and the
    # notice stays 'required'.
    if redirect:
        await audit(
            db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
            action="ownership_email_test_delivery",
        )
        await db.commit()
        logger.info("MKA ownership email for member %s went to the test recipient (owner not notified)", member_id)
        return True
    await db.execute(
        update(MkaMember)
        .where(
            MkaMember.id == member_id, MkaMember.user_id == user_id, MkaMember.claim_epoch == confirm_row.claim_epoch,
            MkaMember.link_status == "provisional",  # type: ignore[arg-type]
        )
        .values(owner_notice="sent")
    )
    await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="ownership_email_sent")
    await db.commit()
    logger.info("MKA ownership email sent for member %s", member_id)
    return True


# --- redeeming ----------------------------------------------------------------------------------------------------


async def _live_row(db: AsyncSession, token: str, action: str):
    """``(parsed, row, member)`` for a token that is valid RIGHT NOW (signature, action, expiry, unused, epoch, the
    member still provisionally linked to the token's account), else ``None``. Reads only."""
    parsed = _parse(token or "")
    if parsed is None or parsed[0] != action:
        return None
    _action, jti, member_id, user_id, epoch, exp = parsed
    now = utcnow()
    if exp < _ts(now):
        return None
    row = await db.get(MkaMemberOwnershipToken, jti, populate_existing=True)
    if (
        row is None or row.used_at is not None or row.expires_at < now or row.member_id != member_id
        or row.user_id != user_id or row.claim_epoch != epoch or row.action != action
    ):
        return None
    member = (
        await db.execute(select(MkaMember).where(MkaMember.id == member_id).execution_options(populate_existing=True))
    ).scalars().first()
    if member is None or not member.active or member.claim_epoch != epoch or member.user_id != user_id:
        return None
    if member.link_status not in _STATUSES[action]:
        return None
    return parsed, row, member


async def check(db: AsyncSession, token: str, action: str) -> bool:
    """GET: is this link still good? Changes nothing."""
    return await _live_row(db, token, action) is not None


async def describe(db: AsyncSession, token: str, action: str) -> Optional[dict]:
    """GET-side of the confirm page: ``{"email": masked, "initial": "J"}`` of the linked account when the link is still
    good, else ``None``. Reads only. The owner sees WHICH account was linked, never its full email (security review M1)."""
    live = await _live_row(db, token, action)
    if live is None:
        return None
    (_a, _jti, _member_id, user_id, _epoch, _exp), _row, _member = live
    account = await db.get(User, user_id)
    if account is None:
        return None
    masked, initial = account_hint(account)
    return {"email": masked, "initial": initial}


async def _is_contested(db: AsyncSession, member_id: int, holder: int) -> bool:
    """Another account has a pending claim on the member AND has proven its inbox (verified email). That is a real
    dispute the owner's "yes" cannot settle. An unproven claimant (``email_unverified``: anybody can type an AMC ID)
    blocks nothing, the same rule ``link_member`` uses when it decides on a contest."""
    rivals = [
        int(c.user_id)
        for c in (
            await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.status == "pending"))
        ).scalars().all()
        if c.user_id != holder
    ]
    return bool(rivals) and bool(await _proven_users(db, rivals))


async def _burn_one(db: AsyncSession, jti: str) -> bool:
    result = await db.execute(
        update(MkaMemberOwnershipToken)
        .where(MkaMemberOwnershipToken.jti == jti, MkaMemberOwnershipToken.used_at.is_(None))  # type: ignore[union-attr]
        .values(used_at=utcnow())
    )
    return result.rowcount == 1


async def _burn_pair(db: AsyncSession, member_id: int, user_id: int, epoch: int, jti: str) -> bool:
    """Atomic single use: exactly one caller flips the presented token; its sibling is burned with it."""
    now = utcnow()
    first = await db.execute(
        update(MkaMemberOwnershipToken)
        .where(MkaMemberOwnershipToken.jti == jti, MkaMemberOwnershipToken.used_at.is_(None))  # type: ignore[union-attr]
        .values(used_at=now)
    )
    if first.rowcount != 1:
        return False
    await db.execute(
        update(MkaMemberOwnershipToken)
        .where(
            MkaMemberOwnershipToken.member_id == member_id, MkaMemberOwnershipToken.user_id == user_id,
            MkaMemberOwnershipToken.claim_epoch == epoch, MkaMemberOwnershipToken.used_at.is_(None),  # type: ignore[union-attr]
        )
        .values(used_at=now)
    )
    return True


async def redeem(db: AsyncSession, token: str, action: str) -> Optional[str]:
    """POST: ``"confirmed"`` / ``"rejected"`` / ``"recorded"`` (a contested confirm: answer logged, nothing decided) when this call did it, else ``None`` (invalid, used, expired, stale).
    Never raises for token problems; one transaction."""
    live = await _live_row(db, token, action)
    if live is None:
        await db.rollback()
        return None
    (_a, jti, member_id, user_id, epoch, _exp), _row, _member = live
    # Lock the member first (the Qaid decisions do the same), then re-read: the link may have changed meanwhile.
    member = (
        await db.execute(select(MkaMember).where(MkaMember.id == member_id).with_for_update().execution_options(populate_existing=True))
    ).scalars().one()
    if member.user_id != user_id or member.link_status not in _STATUSES[action] or member.claim_epoch != epoch:
        await db.rollback()
        return None
    # The token may have expired while this call waited for the member lock: judge it again, under the lock.
    if await _live_row(db, token, action) is None:
        await db.rollback()
        return None
    org_id, now = int(member.org_id), utcnow()

    if action == "confirm":
        if await get_user_org(user_id, org_id, db) is None:  # M7: only an account of the member's org gets the link
            await db.rollback()
            return None
        if await _is_contested(db, member_id, user_id):
            # M1: one click from an inbox must not decide a dispute. Record the answer (this confirm token is used up,
            # the "This wasn't me" token stays live) and leave the link and every claim for the Qaid.
            if not await _burn_one(db, jti):
                await db.rollback()
                return None
            await audit(
                db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id,
                action="ownership_confirm_recorded", reason="contested: left for the Qaid",
            )
            await db.commit()
            return "recorded"
        if not await _burn_pair(db, member_id, user_id, epoch, jti):
            await db.rollback()
            return None
        await db.execute(
            update(MkaMember)
            .where(MkaMember.id == member_id, MkaMember.user_id == user_id, MkaMember.link_status == "provisional")  # type: ignore[arg-type]
            .values(link_status="confirmed", provisional_until=None, owner_notice=None, updated_at=now)
        )
        await db.execute(
            update(MkaMemberClaim)
            .where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id, MkaMemberClaim.status == "pending")
            .values(status="approved", reason="email_confirmed", decided_by=None, decided_at=now)
        )
        await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="ownership_confirmed")
        holder = await apply_confirmed_values(db, member_id)  # M2: the roster values land only now, in the SAME commit
        await db.commit()
        await resync_groups(db, holder)  # best effort, after the commit (never raises)
        return "confirmed"

    if not await _burn_pair(db, member_id, user_id, epoch, jti):
        await db.rollback()
        return None
    # The account's own claim row becomes the permanent "no": _add_pending / blocked_claim refuse any later self-claim.
    own = (
        await db.execute(select(MkaMemberClaim).where(MkaMemberClaim.member_id == member_id, MkaMemberClaim.user_id == user_id))
    ).scalars().first()
    if own is None:
        db.add(
            MkaMemberClaim(
                org_id=org_id, member_id=member_id, user_id=user_id, source="profile_gate", status="rejected",
                reason="owner_rejected", decided_by=None, decided_at=now,
            )
        )
    else:
        own.status, own.reason, own.decided_by, own.decided_at = "rejected", "owner_rejected", None, now
        db.add(own)
    if await unlink_in_transaction(db, member_id, None) != "unlinked":
        await db.rollback()
        return None
    await audit(db, org_id=org_id, actor_user_id=None, member_id=member_id, user_id=user_id, action="ownership_rejected")
    await db.commit()
    await resync_groups(db, user_id)
    return "rejected"
