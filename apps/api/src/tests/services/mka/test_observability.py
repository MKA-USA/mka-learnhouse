"""MKA fork: error-report scrubbing for roster PII. Synthetic data only."""

import re
from pathlib import Path

from src.services.mka import observability as obs

EMAIL, AMC = "jane.doe@example.invalid", "AMC0001234567"


def roster_event():
    return {
        "logger": "src.services.mka.member_claim",
        "message": f"claim failed for {EMAIL}",
        "logentry": {"message": "claim %s", "formatted": f"claim {AMC} 1234567", "params": [EMAIL]},
        "request": {"url": "http://x/api/v1/mka/members/claim/redeem", "data": {"amc_id": AMC}, "cookies": {"s": "t"},
                    "query_string": f"email={EMAIL}", "headers": {"Authorization": "Bearer x", "Accept": "json"}},
        "user": {"email": EMAIL}, "extra": {"amc": AMC},
        "exception": {"values": [{"type": "ValueError", "value": f"bad member {EMAIL} {AMC}",
                                  "stacktrace": {"frames": [{"module": "src.services.mka.member_claim", "vars": {"email": EMAIL, "amc": AMC}}]}}]},
        "breadcrumbs": {"values": [{"message": f"lookup {EMAIL}", "data": {"amc": AMC}, "category": "query"}]},
    }


def test_roster_event_is_scrubbed_everywhere():
    out = obs.scrub_event(roster_event())
    blob = repr(out)
    assert EMAIL not in blob and AMC not in blob and "1234567" not in blob and "Bearer x" not in blob
    assert out["exception"]["values"][0]["type"] == "ValueError"
    assert "vars" not in out["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert "data" not in out["request"] and "cookies" not in out["request"] and "user" not in out
    assert out["request"]["headers"]["Accept"] == "json"


def test_roster_detected_by_frame_module_alone():
    ev = {"exception": {"values": [{"type": "E", "value": f"x {EMAIL}",
                                    "stacktrace": {"frames": [{"module": "src.services.mka.member_ownership", "vars": {"a": EMAIL}}]}}]}}
    out = obs.scrub_event(ev)
    assert EMAIL not in repr(out)


def test_non_roster_event_only_loses_frame_vars():
    ev = {"logger": "src.services.courses", "message": f"hello {EMAIL}",
          "exception": {"values": [{"type": "E", "value": "plain",
                                    "stacktrace": {"frames": [{"module": "src.services.courses.courses", "vars": {"a": 1}}]}}]}}
    out = obs.scrub_event(ev)
    assert out["message"] == f"hello {EMAIL}" and "vars" not in out["exception"]["values"][0]["stacktrace"]["frames"][0]


def test_unreadable_event_is_dropped_and_none_passes():
    assert obs.scrub_event(None) is None
    assert obs.scrub_event({"logger": "member_claim", "exception": {"values": [{"stacktrace": {"frames": ["bad"]}}]}}) is None


def test_harden_engine_hides_sql_parameters():
    from sqlalchemy.exc import StatementError
    from src.core.events.database import engine

    obs.harden_engine()
    assert engine.sync_engine.hide_parameters is True
    err = StatementError("boom", "SELECT 1 WHERE a = :a", {"a": EMAIL}, RuntimeError("x"), hide_parameters=engine.sync_engine.hide_parameters)
    assert EMAIL not in str(err)


def test_app_wires_the_scrubber_and_sentry_flags():
    src = (Path(__file__).resolve().parents[4] / "app.py").read_text()
    init = src[src.index("sentry_sdk.init("):]
    assert "include_local_variables=False" in init and "send_default_pii=False" in init
    assert re.search(r"return scrub_event\(event\)", src) and "harden_engine()" in src
