"""MKA fork: audit every request that returns roster identity data (queue list, member reports).

One ``mka_member_view_audit`` row per request: actor user id, org id, action, scope/filters, the identity tier served and
the row count. NEVER a name, email or AMC id. Failure policy: a read that serves full PII (``majlis``; ``admin`` queue) fails
CLOSED (the read answers 503 and no data leaves); other reads (incl. admin reports: first name + AMC id, and every ``view_goals`` aggregate read) fail OPEN with a warning that carries ids only.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import HTTPException
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_member import MkaMemberViewAudit
from src.services.mka.compliance_scope import Scope
from src.services.mka.member_identity import ADMIN_SOURCES, is_majlis_tier, is_region_tier

logger = logging.getLogger(__name__)

FAIL_CLOSED_TIERS = frozenset({"majlis", "admin"})
# Admin member REPORTS carry first name + AMC id only, so they may fail open; the admin QUEUE shows claimant names and
# emails and stays fail-closed.
FAIL_OPEN_EXCEPTIONS = frozenset({("admin", "view_report")})
# Department goals reads return aggregates only (no member rows), so they fail open for every tier (user decision Q3).
FAIL_OPEN_ACTIONS = frozenset({"view_goals"})


def serving_tier(scope: Scope) -> str:
    if scope.source == "token":
        return "token"
    if is_majlis_tier(scope):
        return "majlis"
    if is_region_tier(scope):
        return "region"
    if scope.source in ADMIN_SOURCES:
        return "admin"
    return "national"


def scope_label(scope: Scope) -> str:
    if scope.kind == "filtered":
        return f"{scope.filter_field}={scope.filter_value}"
    return scope.kind


async def record_view(
    db: AsyncSession, scope: Scope, *, action: str, row_count: int, filters: Optional[str] = None
) -> None:
    """Write the audit row and commit it. Call AFTER the result is built and BEFORE it is returned; raises 503 for a
    full-PII tier when the row cannot be written."""
    tier = serving_tier(scope)
    try:
        db.add(
            MkaMemberViewAudit(
                org_id=int(scope.org_id), actor_user_id=scope.user_id, action=action, scope=scope_label(scope),
                filters=filters, tier=tier, row_count=row_count,
            )
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - never log the exception text (could echo bind values)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning(
            "MKA view audit write failed (%s) action=%s org=%s actor=%s tier=%s",
            type(exc).__name__, action, scope.org_id, scope.user_id, tier,
        )
        if tier in FAIL_CLOSED_TIERS and (tier, action) not in FAIL_OPEN_EXCEPTIONS and action not in FAIL_OPEN_ACTIONS:
            raise HTTPException(status_code=503, detail="Audit unavailable") from None
