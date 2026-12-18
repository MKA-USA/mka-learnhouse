"""MKA fork: Qaid claim links (spec "Path 3"). Mint and redeem HMAC-signed, single-use claim tokens.

Token: ``<b64url(json{jti,m,e,x})>.<b64url(HMAC-SHA256(secret, "jti|member_id|claim_epoch|exp"))>``. The signing
key is ``MKA_MEMBER_CLAIM_SECRET``, read at call time; without it minting is refused (503) and nothing redeems.
Tokens, secrets and signatures are never logged or audited (the ``jti`` is fine).

Redeem outcome is NEVER visible to the caller (the HTTP layer always answers ``submitted``). Order of checks:
signature -> signed exp -> token row (exists, unused, not expired) -> epoch -> redeemer in the member's org ->
``inbox_proven`` -> the MINTER's CURRENT scope still covers the member -> atomic consume + ``link_member(..,
"claim_link")`` in one commit. The jti is burned only on terminal outcomes (see :func:`redeem`).
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

from fastapi import HTTPException, Request
from sqlalchemy import update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMember, MkaMemberClaimToken, utcnow
from src.security.org_auth import get_user_org
from src.security.rbac.constants import is_admin
from src.services.mka.compliance_scope import Scope, _same, resolve_scope
from src.services.mka import member_claim
from src.services.mka.member_link import audit, blocked_claim, email_is_shared, last_name_matches, link_member
from src.services.mka.member_office import OFFICE_ACCOUNT_REASON, OfficeAccountError, is_office_account
from src.services.security.mka_signup_guard import mka_rate_limit_bucket
from src.services.security.rate_limiting import check_rate_limit
from src.services.users.users import inbox_proven

logger = logging.getLogger(__name__)

TOKEN_TTL = timedelta(days=7)  # security review M3: was 14
USER_LIMIT_PER_DAY = 10
USER_WINDOW_SECONDS = 24 * 60 * 60
# Claim links are redeemed at sign-up drives, where a whole mosque shares one IP: 60/hour leaves room for that while
# the per-account limit (10/day) stays the real brake.
IP_LIMIT_PER_HOUR = 60
IP_WINDOW_SECONDS = 60 * 60


class ClaimSecretMissing(RuntimeError):
    """``MKA_MEMBER_CLAIM_SECRET`` is unset or empty."""


def _secret() -> bytes:
    value = os.environ.get("MKA_MEMBER_CLAIM_SECRET", "")
    if not value:
        raise ClaimSecretMissing("MKA_MEMBER_CLAIM_SECRET is not configured")
    return value.encode()


def claim_secret_configured() -> bool:
    return bool(os.environ.get("MKA_MEMBER_CLAIM_SECRET", ""))


def _ts(dt: datetime) -> int:
    """Epoch seconds of a naive-UTC datetime (``utcnow()`` convention)."""
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: bytes, jti: str, member_id: int, epoch: int, exp: int) -> bytes:
    return hmac.new(secret, f"{jti}|{member_id}|{epoch}|{exp}".encode(), hashlib.sha256).digest()


def _scope_could_manage(scope: Scope, member: MkaMember) -> bool:
    """Pure scope check (private; use :func:`scope_manages_member`). Superadmin / ``admin_role`` see every member;
    a filtered Qaid scope (``majlis`` or ``region``) must match the member. A department filter, ``own`` and
    ``none`` never manage members. NOTE ``admin_role`` also covers org maintainers, which
    :func:`scope_manages_member` narrows to real admins."""
    if scope.org_id != member.org_id:
        return False
    if scope.source in {"superadmin", "admin_role"}:
        return True
    if scope.kind == "filtered" and scope.filter_field in {"majlis", "region"}:
        return _same(getattr(member, scope.filter_field), scope.filter_value)
    return False


async def scope_manages_member(db: AsyncSession, scope: Scope, member: MkaMember) -> bool:
    """THE scope predicate for managing a roster member (Task 6, the approval queue, reuses it): superadmin, org
    ADMIN (not maintainers), or a filtered majlis/region Qaid whose unit matches the member."""
    if not _scope_could_manage(scope, member):
        return False
    if scope.source == "admin_role":
        membership = await get_user_org(scope.user_id or 0, member.org_id, db)
        return membership is not None and is_admin(membership.role_id)
    return True


async def mint_token(db: AsyncSession, member: MkaMember, issued_by: int) -> tuple[str, Any]:
    """Record a jti row (committed) and return ``(token, expires_at)``. Raises :class:`ClaimSecretMissing`."""
    secret = _secret()
    jti = secrets.token_urlsafe(16)
    now = utcnow()
    expires_at = now + TOKEN_TTL
    # One live link per member: a new one kills every earlier unredeemed link (a leaked/forwarded old link dies)
    # Lock the member row first (and refresh it: claim_epoch may have moved) so two concurrent mints serialize and the
    # second one revokes the first one's link. Held until the commit below.
    await db.execute(
        select(MkaMember).where(MkaMember.id == member.id).with_for_update().execution_options(populate_existing=True)
    )
    superseded = await _revoke_open(db, member.id, now)
    if superseded:
        await audit(
            db, org_id=member.org_id, actor_user_id=issued_by, member_id=member.id, user_id=None,
            action="claim_link_revoked", reason=f"superseded by a new link ({superseded})",
        )
    exp = _ts(expires_at)
    payload = {"j": jti, "m": member.id, "e": member.claim_epoch, "x": exp}
    db.add(
        MkaMemberClaimToken(
            jti=jti, member_id=member.id, claim_epoch=member.claim_epoch, issued_by=issued_by,
            issued_at=now, expires_at=expires_at,
        )
    )
    await audit(
        db, org_id=member.org_id, actor_user_id=issued_by, member_id=member.id, user_id=None,
        action="claim_link_minted", reason=f"jti={jti}",
    )
    await db.commit()
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(_sign(secret, jti, int(member.id), int(member.claim_epoch), exp))
    return f"{body}.{sig}", expires_at


_INT64_MAX = 2**63 - 1


def _parse(token: str) -> Optional[tuple[str, int, int, int]]:
    """Signature-valid ``(jti, member_id, epoch, exp)`` or ``None`` for anything malformed or tampered."""
    try:
        secret = _secret()
        body, sig = token.split(".")
        payload = json.loads(_unb64(body))
        jti, member_id, epoch, exp = payload["j"], payload["m"], payload["e"], payload["x"]
        if not isinstance(jti, str) or any(type(v) is not int for v in (member_id, epoch, exp)):
            return None
        # a signature-valid token can still carry a value no database integer holds: refuse it cleanly
        if not (0 < member_id <= _INT64_MAX and 0 <= epoch <= _INT64_MAX and 0 <= exp <= _INT64_MAX):
            return None
        if not hmac.compare_digest(_unb64(sig), _sign(secret, jti, member_id, epoch, exp)):
            return None
        return jti, member_id, epoch, exp
    except ClaimSecretMissing:
        logger.warning("MKA claim link redeem refused: secret not configured")
        return None
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError, binascii.Error, UnicodeError, AttributeError):
        return None


async def _minter_covers(db: AsyncSession, request: Optional[Request], issued_by: Optional[int], member: MkaMember) -> bool:
    if issued_by is None:
        return False
    try:
        scope = await resolve_scope(request, SimpleNamespace(id=issued_by), member.org_id, None, db)  # type: ignore[arg-type]
    except HTTPException:
        return False
    except Exception:  # noqa: BLE001 - fail closed
        logger.warning("MKA claim link: minter scope resolution failed (failing closed)", exc_info=True)
        return False
    return await scope_manages_member(db, scope, member)


async def _revoke_open(db: AsyncSession, member_id: int, now) -> int:
    """Invalidate every unredeemed, unexpired link of this member (``used_at`` set, ``used_by`` stays NULL). No commit."""
    result = await db.execute(
        update(MkaMemberClaimToken)
        .where(
            MkaMemberClaimToken.member_id == member_id,
            MkaMemberClaimToken.used_at.is_(None),  # type: ignore[union-attr]
            MkaMemberClaimToken.expires_at > now,
        )
        .values(used_at=now)
    )
    return int(result.rowcount or 0)


async def revoke_tokens(db: AsyncSession, member: MkaMember, actor_user_id: int) -> int:
    """Revoke every open claim link of ``member`` (audited, committed). Returns how many were killed. The caller has
    already decided that ``actor_user_id`` may manage the member."""
    killed = await _revoke_open(db, member.id, utcnow())
    if killed:
        await audit(
            db, org_id=member.org_id, actor_user_id=actor_user_id, member_id=member.id, user_id=None,
            action="claim_link_revoked", reason=f"revoked by {actor_user_id} ({killed})",
        )
    await db.commit()
    return killed


async def redeem(db: AsyncSession, token: str, user: Any, request: Optional[Request] = None) -> bool:
    """True only when ``user`` was linked. Never raises for outcomes.

    Recoverable rejections (``not_in_org``, ``email_not_verified``, ``minter_lost_scope``) are audited WITHOUT using
    up the jti, so the recipient can fix the cause (verify the email) and open the same link again. The jti is
    consumed only on terminal outcomes: success, expired, ``epoch_mismatch`` and a ``link_member`` that returned
    False. The consume and ``link_member`` share one commit."""
    parsed = _parse(token or "")
    if parsed is None:
        return False
    jti, member_id, epoch, exp = parsed
    now = utcnow()
    if exp < _ts(now):  # signed expiry, checked before any database access
        return False
    user_id = int(user.id)

    member = await db.get(MkaMember, member_id)
    if member is None:
        return False
    org_id = member.org_id

    async def finish(why: str, *, burn: bool) -> bool:
        if burn:
            await _consume(db, jti, member_id, user_id, now)
        await audit(
            db, org_id=org_id, actor_user_id=user_id, member_id=member_id, user_id=user_id,
            action="claim_link_rejected", reason=f"{why} jti={jti}",
        )
        await db.commit()
        return False

    row = (
        await db.execute(
            select(MkaMemberClaimToken).where(MkaMemberClaimToken.jti == jti, MkaMemberClaimToken.member_id == member_id)
        )
    ).scalars().first()
    if await is_office_account(db, user_id):  # the link stays usable: the member redeems it from the personal account
        return await finish(OFFICE_ACCOUNT_REASON, burn=False)
    if row is None or row.used_at is not None:
        return await finish("unknown_or_used", burn=False)
    if row.expires_at < now:
        return await finish("expired", burn=True)
    if row.claim_epoch != epoch or member.claim_epoch != epoch:
        return await finish("epoch_mismatch", burn=True)
    if row.issued_by is not None and int(row.issued_by) == user_id:  # the minter cannot hand the link to themselves
        return await finish("minter_cannot_redeem", burn=False)
    if await get_user_org(user_id, org_id, db) is None:
        return await finish("not_in_org", burn=False)
    if not inbox_proven(user):
        return await finish("email_not_verified", burn=False)
    # M3: a link is an introduction, not a proof of identity. The account's last name must equal the roster row's
    # (same rule as a self-claim); a wrong account neither links nor burns the link for the rightful recipient.
    if not last_name_matches(getattr(user, "last_name", "") or "", member.last_name or ""):
        return await finish("last_name_mismatch", burn=False)
    if not await _minter_covers(db, request, row.issued_by, member):
        return await finish("minter_lost_scope", burn=False)

    if await blocked_claim(db, member_id, user_id, hard_only=True):  # a Qaid rejection / admin unlink is final
        return await finish("not_linked", burn=True)
    if not await _consume(db, jti, member_id, user_id, now):  # lost a race with another redeem
        return await finish("unknown_or_used", burn=False)
    roster_email = (member.sf_email or "").strip()
    # the self-claim rule (a): a proven inbox equal to the roster email, and an address no other active member shares
    proven_owner = (
        inbox_proven(user)
        and member_claim._same_email(getattr(user, "email", None), roster_email)
        and not await email_is_shared(db, int(org_id), roster_email)
    )
    try:
        if proven_owner:  # the account IS the roster mailbox: confirmed at once
            linked = await link_member(db, member_id, user_id, "claim_link", row.issued_by)  # commits on success
        else:  # provisional until the roster owner or the Qaid confirms; the Qaid gets the confirm item
            staged = await db.begin_nested()
            if not await member_claim._add_pending(
                db, org_id=org_id, member_id=member_id, user_id=user_id, source="profile_gate", reason="provisional_link",
                revive=("expired", "superseded"), refresh_pending=True,
            ):
                await db.rollback()  # the whole transaction: also undoes the jti consume above (the link stays usable)
                return await finish("not_linked", burn=False)
            # Mirror self-claim (member_claim._link_provisionally): the owner email goes ONLY to a roster address that
            # is not the redeemer's own. Equal-but-shared (or unproven) means the "yes" would land in the redeemer's
            # inbox: no email, no notice, so neither a click nor the 30-day clock can confirm it; the Qaid does.
            notify = (
                bool(roster_email)
                and not member_claim._same_email(getattr(user, "email", None), roster_email)
                and not await email_is_shared(db, int(org_id), roster_email)  # a family inbox must not confirm anything
            )
            linked = await link_member(
                db, member_id, user_id, "claim_link", row.issued_by, provisional=True,
                owner_notice="required" if notify else None,
            )
            if not linked:
                await staged.rollback()
            elif notify:
                member_claim._schedule_ownership_email(db, request, member_id, user_id)
    except OfficeAccountError:  # unreachable after the check above; kept so a race can never burn the token
        await db.rollback()
        return await finish(OFFICE_ACCOUNT_REASON, burn=False)
    if not linked:
        return await finish("not_linked", burn=False)  # consume is already pending in this session
    return True


async def _consume(db: AsyncSession, jti: str, member_id: int, user_id: int, now) -> bool:
    """Atomic single use: exactly one caller flips ``used_at``. No commit."""
    result = await db.execute(
        update(MkaMemberClaimToken)
        .where(
            MkaMemberClaimToken.jti == jti,
            MkaMemberClaimToken.member_id == member_id,
            MkaMemberClaimToken.used_at.is_(None),  # type: ignore[union-attr]
        )
        .values(used_at=now, used_by=user_id)
    )
    return result.rowcount == 1


def rate_state(user_id: int, ip: Optional[str]) -> str:
    """``ok`` | ``limited`` | ``unavailable``. Fails CLOSED (a limiter error means no redeem attempt)."""
    try:
        allowed, _n, _r = check_rate_limit(
            key=f"mka_claim_link:user:{user_id}", max_attempts=USER_LIMIT_PER_DAY, window_seconds=USER_WINDOW_SECONDS
        )
        if not allowed:
            return "limited"
        if ip and ip != "unknown":
            allowed, _n, _r = check_rate_limit(
                key=f"mka_claim_link:ip:{mka_rate_limit_bucket(ip)}",
                max_attempts=IP_LIMIT_PER_HOUR, window_seconds=IP_WINDOW_SECONDS,
            )
            if not allowed:
                return "limited"
    except Exception:  # noqa: BLE001
        logger.warning("MKA claim link rate limit unavailable (failing closed)", exc_info=True)
        return "unavailable"
    return "ok"
