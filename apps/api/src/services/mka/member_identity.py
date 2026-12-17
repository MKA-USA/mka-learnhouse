"""MKA fork: how much of a roster member's identity a viewer may see (shared by the member reports and the Qaid queue).

The tier follows the viewer's ``compliance_scope.Scope``; the server enforces it, the client never filters:

* ``filtered`` majlis (majlis Qaid)      ``first_name``, ``last_name``, ``amc_id``;
* ``filtered`` region (regional Qaid)    ``first_name``, ``last_initial``, ``amc_id``;
* everybody else (national, department, admin)  ``first_name``, ``amc_id``.
"""

from __future__ import annotations

from src.services.mka.compliance_scope import Scope

ADMIN_SOURCES = frozenset({"superadmin", "admin_role"})


def is_majlis_tier(scope: Scope) -> bool:
    return scope.kind == "filtered" and scope.filter_field == "majlis"


def is_region_tier(scope: Scope) -> bool:
    return scope.kind == "filtered" and scope.filter_field == "region"


def tier_identity(scope: Scope, m) -> dict:
    """The identity fields of one roster member (anything with the ``mka_member`` attributes) for this viewer."""
    if is_majlis_tier(scope):
        return {"first_name": m.first_name, "last_name": m.last_name, "amc_id": m.amc_id}
    if is_region_tier(scope):
        last = (m.last_name or "").strip()
        return {"first_name": m.first_name, "last_initial": f"{last[0]}." if last else "", "amc_id": m.amc_id}
    return {"first_name": m.first_name, "amc_id": m.amc_id}


def full_account_view(scope: Scope) -> bool:
    """Whether the viewer sees a claimant's full account name and email (majlis tier, admins)."""
    return is_majlis_tier(scope) or scope.source in ADMIN_SOURCES
