"""MKA fork: pre-provision Ilm accounts for OFFICE mailboxes (owner decision 2026-12-19).

When the national office has loaded the Reporting Center roster (``mka_compliance_expected``), every office mailbox that is a
live Google Workspace account gets an Ilm account up front, in its managed groups and enrolled in its required cycle courses,
without waiting for the holder's first sign-in.

TRUST MODEL. Only addresses on a Google-only domain (``MKA_GOOGLE_ONLY_DOMAINS``) are provisioned. Every non-Google path is
blocked for those addresses (password, magic link, reset, signup, session issue) and the Google path requires ``hd == domain``,
so the account can only ever be entered by the Workspace owner of that mailbox. That is the ONLY reason it is acceptable to
give such an account officeholder attributes before its first login (see ``attributes.refresh_attributes``, which accepts
``PROVISION_SIGNUP_METHOD`` as proof only for a Google-only address that is on the expected roster of one of the user's orgs).

The account represents the OFFICE, not the person: first_name = role title, last_name = Majlis / region / "National".
``person_name`` is NEVER copied onto the user. The user is created directly (not through ``users.create_user``): no email of
any kind is sent, no ``USER_SIGNED_UP`` analytics/webhook fires. Password stays "" and ``email_verified`` False.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession as _SaSession
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_automation import MkaAutomationEvent
from src.db.mka_compliance import MkaComplianceExpected
from src.db.trail_runs import TrailRun
from src.db.user_organizations import UserOrganization
from src.db.usergroup_user import UserGroupUser
from src.db.users import User
from src.services.auth.mka_google_only import _google_only_domains, is_google_only_email

logger = logging.getLogger(__name__)

PROVISION_SIGNUP_METHOD = "mka_office_provision"
AUDIT_EVENT = "office_provision"
MEMBER_ROLE_ID = 4  # the global "User" role, as create_user assigns
CHUNK = 50
_LEVEL_RANK = {"national": 0, "regional": 1, "local": 2}
_NAME_MAX = 100


class ProvisionRefused(Exception):
    """The run is refused as a whole (nothing written). ``detail`` is safe to return (counts, no addresses)."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:2]}…@{domain}"


def _clean(value: Optional[str]) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", (value or "")).strip()[:_NAME_MAX]


def office_names(row: Any) -> tuple[str, str]:
    """(first_name, last_name) for the OFFICE: role title, then Majlis / region / "National". Never the person."""
    first = _clean(row.role_title) or "Office"
    last = _clean(row.majlis) or _clean(row.region) or "National"
    return first, last


def _pick(rows: list[Any]) -> Any:
    """Deterministic row for the names: national > regional > local, then role_title, then id."""
    return sorted(rows, key=lambda r: (_LEVEL_RANK.get((r.level or "").lower(), 9), (r.role_title or ""), r.id or 0))[0]


def _username_base(email: str) -> str:
    local = email.split("@", 1)[0].lower()
    base = re.sub(r"[^a-z0-9._-]", "", local)[:30]
    return base or "office"


async def _unique_username(db: AsyncSession, email: str, used: set[str]) -> str:
    base = _username_base(email)
    cand, n = base, 1
    while True:
        taken = cand in used or (await db.execute(select(User.id).where(User.username == cand))).first() is not None
        if not taken:
            used.add(cand)
            return cand
        n += 1
        cand = f"{base}{n}"


async def _check_batch_limit(db: AsyncSession, org_id: int, n: int) -> dict:
    """``check_limits_with_usage("members")`` semantics for the WHOLE batch. Stricter than upstream on purpose: a paid plan's
    tracked overage is not assumed to be acceptable for a bulk run, so ANY projected excess refuses."""
    from src.security.features_utils.resolve import resolve_feature
    from src.security.features_utils.usage import _get_actual_member_count, _get_org_config

    org_config = await _get_org_config(org_id, db)
    if org_config is None:
        raise ProvisionRefused(409, {"error": "org_has_no_config"})
    resolved = resolve_feature("members", org_config.config or {}, org_id)
    if not resolved["enabled"]:
        raise ProvisionRefused(409, {"error": "members_not_enabled"})
    limit = resolved["limit"]
    current = await _get_actual_member_count(org_id, db)
    info = {"members_now": current, "to_create": n, "members_limit": limit}
    if limit != 0 and current + n > limit:  # 0 = unlimited
        raise ProvisionRefused(409, {"error": "member_limit_exceeded", **info})
    return info


def _new_session(db: AsyncSession) -> _SaSession:
    return _SaSession(bind=db.bind, expire_on_commit=False)


async def _post_create(db: AsyncSession, snap: Any, org_id: int, counts: dict) -> None:
    """Group sync + auto-enrol for ONE created user, through the same entry points a login uses (own sessions, never raise).
    Flag-gated exactly like login: identity sync (which also runs the course-audience sync) when it is on, else the
    course-audience sync alone; auto-enrol honours MKA_AUTOENROLL_ENABLED."""
    from src.services.mka import automation_enroll as enroll
    from src.services.mka import course_audience as ca
    from src.services.mka import identity_sync as isync

    factory = lambda: _new_session(db)  # noqa: E731
    try:
        if isync.enabled():
            await isync.identity_sync_user(factory, snap)
        elif ca.enabled():
            async with factory() as s:
                try:
                    await ca.sync_user(s, snap.id, [org_id])
                except Exception:  # noqa: BLE001
                    await s.rollback()
                    raise
    except Exception as exc:  # noqa: BLE001
        logger.error("MKA office provision: group sync failed (ignored): %s", type(exc).__name__)
    plan = await enroll.autoenroll_user(factory, snap)
    counts["enrolled"] += len(plan.course_ids) if plan.reason in (None,) else 0
    try:
        async with factory() as s:
            counts["groups_added"] += (
                await s.execute(select(func.count()).select_from(UserGroupUser).where(UserGroupUser.user_id == snap.id))
            ).scalar_one()
    except Exception as exc:  # noqa: BLE001
        logger.error("MKA office provision: group count failed (ignored): %s", type(exc).__name__)


async def provision_office_accounts(
    db: AsyncSession,
    org_id: int,
    cycle_id: int,
    *,
    actor_user_id: int,
    dry_run: bool = True,
    limit: Optional[int] = None,
) -> dict:
    from src.security.features_utils.usage import increase_feature_usage
    from src.services.mka import attributes as attrs

    if not _google_only_domains():
        raise ProvisionRefused(409, {"error": "MKA_GOOGLE_ONLY_DOMAINS is empty: office accounts are only provisioned for Google-only domains"})

    rows = (
        await db.execute(
            select(MkaComplianceExpected).where(
                MkaComplianceExpected.org_id == org_id, MkaComplianceExpected.cycle_id == cycle_id
            )
        )
    ).scalars().all()
    by_email: dict[str, list[Any]] = {}
    for r in rows:
        e = (r.email or "").strip().lower()
        if e:
            by_email.setdefault(e, []).append(r)

    counts: dict[str, Any] = {
        "dry_run": dry_run, "candidates": len(by_email), "created": 0, "would_create": 0,
        "skipped": {"not_google_only": 0, "exists": 0, "exists_not_member": 0, "over_limit_param": 0},
        "groups_added": 0, "enrolled": 0, "failed": 0, "errors": [],
    }
    to_create: list[tuple[str, Any]] = []
    for email in sorted(by_email):
        if not is_google_only_email(email):
            counts["skipped"]["not_google_only"] += 1
            continue
        existing = (await db.execute(select(User.id).where(func.lower(User.email) == email))).first()
        if existing is not None:
            member = (
                await db.execute(
                    select(UserOrganization.user_id).where(
                        UserOrganization.user_id == existing[0], UserOrganization.org_id == org_id
                    )
                )
            ).first()
            counts["skipped"]["exists" if member is not None else "exists_not_member"] += 1
            continue
        to_create.append((email, _pick(by_email[email])))
    if limit is not None and limit >= 0 and len(to_create) > limit:
        counts["skipped"]["over_limit_param"] = len(to_create) - limit
        to_create = to_create[:limit]
    counts["would_create"] = len(to_create)

    if to_create:
        counts["member_limit"] = await _check_batch_limit(db, org_id, len(to_create))  # raises ProvisionRefused
    if dry_run:
        await db.rollback()  # a dry run writes nothing
        return counts

    used: set[str] = set()
    now = str(datetime.now())
    for start in range(0, len(to_create), CHUNK):
        created_snaps: list[Any] = []
        for email, row in to_create[start:start + CHUNK]:
            try:
                async with db.begin_nested():
                    first, last = office_names(row)
                    user = User(
                        username=await _unique_username(db, email, used), first_name=first, last_name=last,
                        email=email, password="", user_uuid=f"user_{uuid4()}", email_verified=False,
                        signup_method=PROVISION_SIGNUP_METHOD, creation_date=now, update_date=now,
                    )
                    db.add(user)
                    await db.flush()
                    db.add(UserOrganization(user_id=user.id, org_id=org_id, role_id=MEMBER_ROLE_ID,
                                            creation_date=now, update_date=now))
                    await db.flush()
                    arow, _changed = await attrs.refresh_attributes(db, user, action="derive", actor_user_id=actor_user_id)
                    await db.flush()
                    if not attrs.is_address_proven(arow, user):  # the proof rule did not hold: undo this user
                        raise RuntimeError("unproven")
                    await increase_feature_usage("members", org_id, db)
                    created_snaps.append(SimpleNamespace(id=user.id, email=user.email, signup_method=user.signup_method))
            except Exception as exc:  # noqa: BLE001 - one failure never aborts the rest
                counts["failed"] += 1
                counts["errors"].append({"email": mask_email(email), "error": type(exc).__name__})
                logger.error("MKA office provision: one account failed (rolled back): %s", type(exc).__name__)
        await db.commit()
        counts["created"] += len(created_snaps)
        for snap in created_snaps:
            await _post_create(db, snap, org_id, counts)

    db.add(MkaAutomationEvent(
        org_id=org_id, delivery_id=f"{AUDIT_EVENT}:{uuid4()}", event=AUDIT_EVENT, user_id=actor_user_id, status="processed",
        note=json.dumps({"actor_user_id": actor_user_id, "cycle_id": cycle_id, "candidates": counts["candidates"],
                         "created": counts["created"], "skipped": counts["skipped"], "failed": counts["failed"],
                         "groups_added": counts["groups_added"], "enrolled": counts["enrolled"]}, sort_keys=True),
        received_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))
    await db.commit()
    return counts


def http_error(exc: ProvisionRefused) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


__all__ = ["PROVISION_SIGNUP_METHOD", "ProvisionRefused", "provision_office_accounts", "mask_email", "office_names", "http_error"]
