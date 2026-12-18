"""MKA fork: keep roster PII out of error reports (Sentry ``before_send`` scrubber, SQL bind-parameter hiding).

Sentry is not configured on dev/prod today; this is preventive. ``app.py`` calls :func:`scrub_event` from its
``before_send`` and :func:`harden_engine` once at start-up.

Roster events (logger, stack frame module, transaction or request URL under the member roster) lose their local
variables, request body/cookies/query string, breadcrumb messages/data, and every exception/log message that contains an
``@`` or a run of 6+ digits. All other events only lose frame variables (the app also sets ``include_local_variables=False``).
"""

from __future__ import annotations

import re
from typing import Any, Optional

ROSTER_MODULES = (
    "members_import", "member_claim", "member_ownership", "member_link", "member_queue", "member_reports",
    "member_identity", "mka_members", "mka_ownership", "member_view_audit",
)
ROSTER_URL_PARTS = ("/mka/members", "/mka/ownership")
REDACTED = "[redacted]"
_DIGITS = re.compile(r"\d{6,}")


def _sensitive_text(text: Any) -> bool:
    return isinstance(text, str) and ("@" in text or _DIGITS.search(text) is not None)


def _scrub_text(text: Any) -> Any:
    return REDACTED if _sensitive_text(text) else text


def _frames(event: dict):
    for exc in (event.get("exception") or {}).get("values") or []:
        yield from (exc.get("stacktrace") or {}).get("frames") or []
    yield from (event.get("stacktrace") or {}).get("frames") or []


def is_roster_event(event: dict) -> bool:
    logger_name = event.get("logger") or ""
    if any(m in logger_name for m in ROSTER_MODULES):
        return True
    url = ((event.get("request") or {}).get("url")) or event.get("transaction") or ""
    if any(part in url for part in ROSTER_URL_PARTS):
        return True
    return any(
        any(m in (f.get("module") or "") or m in (f.get("abs_path") or f.get("filename") or "") for m in ROSTER_MODULES)
        for f in _frames(event)
    )


def scrub_event(event: Optional[dict]) -> Optional[dict]:
    """Sentry ``before_send`` body: returns the (scrubbed) event. Never raises: on an unexpected shape the event is dropped."""
    if event is None:
        return None
    try:
        roster = is_roster_event(event)
        for frame in _frames(event):
            frame.pop("vars", None)
        if not roster:
            return event
        req = event.get("request")
        if isinstance(req, dict):
            for key in ("data", "cookies", "query_string", "env"):
                req.pop(key, None)
            headers = req.get("headers")
            if isinstance(headers, dict):
                for key in list(headers):
                    if key.lower() in ("authorization", "cookie", "x-api-key"):
                        headers[key] = REDACTED
        event.pop("user", None)
        event.pop("extra", None)
        for exc in (event.get("exception") or {}).get("values") or []:
            exc["value"] = _scrub_text(exc.get("value"))
        if "message" in event:
            event["message"] = _scrub_text(event["message"])
        entry = event.get("logentry")
        if isinstance(entry, dict):
            entry["message"] = _scrub_text(entry.get("message"))
            entry["formatted"] = _scrub_text(entry.get("formatted"))
            entry.pop("params", None)
        crumbs = event.get("breadcrumbs")
        values = crumbs.get("values") if isinstance(crumbs, dict) else crumbs
        for crumb in values or []:
            crumb["message"] = _scrub_text(crumb.get("message"))
            crumb.pop("data", None)
        return event
    except Exception:  # noqa: BLE001 - a scrubber that cannot read the event must not let it through
        return None


def harden_engine() -> None:
    """Keep bind parameters (member names, emails, AMC ids) out of SQLAlchemy ``StatementError`` text."""
    from src.core.events.database import engine

    engine.sync_engine.hide_parameters = True
