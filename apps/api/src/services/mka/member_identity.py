"""MKA fork: how much of a roster member's identity a viewer may see (shared by the member reports and the Qaid queue).

The tier follows the viewer's ``compliance_scope.Scope``; the server enforces it, the client never filters:

* ``filtered`` majlis (majlis Qaid)      ``first_name``, ``last_name``, ``amc_id``;
* ``filtered`` region (regional Qaid)    ``first_name``, ``last_initial``, ``amc_id``;
* everybody else (national, department, admin)  ``first_name``, ``amc_id``.

Two opt-ins sit on top of the tiers:

* the Qaid queue passes ``include_roster_email`` for its unclaimed / pending rows: the MAJLIS tier then also gets the
  member's roster email (``sf_email``, so the Qaid can tell a claimant's account from the roster owner). Region, national,
  department, admin (superadmin / admin_role) and token viewers never get it (owner decision 2026-12-20);
* ``rollups_only`` (an org API token): no per-member identity at all; reports serve rollups and lessons, never rows.
"""

from __future__ import annotations

from src.services.mka.compliance_scope import Scope

ADMIN_SOURCES = frozenset({"superadmin", "admin_role"})


def is_majlis_tier(scope: Scope) -> bool:
    return scope.kind == "filtered" and scope.filter_field == "majlis"


def is_region_tier(scope: Scope) -> bool:
    return scope.kind == "filtered" and scope.filter_field == "region"


def rollups_only(scope: Scope) -> bool:
    """An org API token (``Scope("all", org, "token")``): member reports return rollups and lessons, no ``rows``."""
    return scope.kind == "all" and scope.source == "token"


def tier_identity(scope: Scope, m, *, include_roster_email: bool = False) -> dict:
    """The identity fields of one roster member (anything with the ``mka_member`` attributes) for this viewer.
    ``include_roster_email`` is honoured for the majlis tier only."""
    if is_majlis_tier(scope):
        out = {"first_name": m.first_name, "last_name": m.last_name, "amc_id": m.amc_id}
        if include_roster_email:
            out["email"] = m.sf_email
        return out
    if is_region_tier(scope):
        last = (m.last_name or "").strip()
        return {"first_name": m.first_name, "last_initial": f"{last[0]}." if last else "", "amc_id": m.amc_id}
    return {"first_name": m.first_name, "amc_id": m.amc_id}


def full_account_view(scope: Scope) -> bool:
    """Whether the viewer sees a claimant's full account name and email (majlis tier, admins)."""
    return is_majlis_tier(scope) or scope.source in ADMIN_SOURCES
