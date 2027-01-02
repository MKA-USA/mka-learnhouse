"""MKA fork: who may do what with course campaigns (spec 2026-12-31-mka-course-campaigns-design.md).

* **admin**  superadmin or org admin role: everything, for everyone.
* **head**   a national Mohtamim / Naib Mohtamim, from their OWN proven, non-stale attributes: drafts, previews and
             submits for their department only, and sees that department's campaigns.
* **viewer** the national Sadr, Motamid and Aitmad offices (also when they hold an org role): sees everything.

Everyone else gets nothing, and so does every API token. Department heads are looked up separately because
``resolve_scope`` answers ``all`` with no department for some of them and ``filtered`` also covers Qaids.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.user_organizations import UserOrganization
from src.db.users import APITokenUser, BackofficeAPITokenUser, User
from src.services.mka import attributes as attrs
from src.services.mka import compliance_scope, course_audience

ADMIN_SOURCES = ("superadmin", "admin_role")
HEAD_ROLES = ("mohtamim", "naib_mohtamim")


@dataclass(frozen=True)
class Access:
    user_id: int
    org_id: int
    is_admin: bool
    view_all: bool
    department: str | None  # set for a department head (an admin may also be one)

    @property
    def head_department(self) -> str | None:
        """The department this caller is limited to when drafting; ``None`` for an admin (no limit)."""
        return None if self.is_admin else self.department

    @property
    def can_draft(self) -> bool:
        return self.is_admin or self.department is not None


def _refused() -> HTTPException:
    return HTTPException(status_code=403, detail="Campaign access required")


async def is_org_admin(request: Request, current_user, org_id: int, db: AsyncSession) -> bool:
    """Superadmin or org admin session. Maintainers, tokens and non-members are not."""
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):
        return False
    try:
        scope = await compliance_scope.resolve_scope(request, current_user, org_id, None, db)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return False
    return scope.source in ADMIN_SOURCES


async def _own_attributes(db: AsyncSession, user_id: int) -> dict:
    """The caller's attributes when the row is fresh AND the address is proven, else empty. Trusted exactly as the
    recipients are (a multi-org account counts only its parsed identity, never an override or roster layer)."""
    user = await db.get(User, user_id)
    if user is None:
        return {}
    orgs = (
        await db.execute(
            select(func.count(func.distinct(UserOrganization.org_id))).where(UserOrganization.user_id == user_id)
        )
    ).scalar() or 0
    viewer = course_audience.trusted_viewer(await attrs.get_row(db, user_id), user, orgs)
    return viewer or {}


async def resolve_access(request: Request, current_user, org_id: int, db: AsyncSession) -> Access:
    """403 for API tokens, non-members and anyone the spec's permission table does not name."""
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):
        raise _refused()
    scope = await compliance_scope.resolve_scope(request, current_user, org_id, None, db)
    is_admin = scope.source in ADMIN_SOURCES
    own = await _own_attributes(db, scope.user_id)  # type: ignore[arg-type]
    department = None
    if own.get("status") == "matched" and own.get("level") == "national" and own.get("role") in HEAD_ROLES:
        department = own.get("department") or None
    view_all = is_admin or compliance_scope.attributes_grant_all(own)
    if not (view_all or department):
        raise _refused()
    return Access(scope.user_id, scope.org_id, is_admin, view_all, department)  # type: ignore[arg-type]
