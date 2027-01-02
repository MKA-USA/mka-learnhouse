"""MKA fork: API<->UI contract fixtures for the Campaigns screen.

Dumps the REAL JSON of the campaign routes (synthetic people only) into ``apps/web/tests/fixtures/mka-campaigns/*.json``;
``mka-campaigns-contract.test.mjs`` checks them against ``services/mka/campaigns.types.ts``.

Normal run: asserts the committed fixtures still match what the API returns (drift = the UI contract changed).
Regenerate: ``MKA_DUMP_CONTRACT=1 uv run --with greenlet pytest src/tests/routers/test_mka_campaigns_contract_dump.py``."""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.db.mka_automation import MkaAutomationSendLog
from src.services.mka import campaign_run
from src.tests.routers.test_mka_campaigns_router import (  # noqa: F401
    ADMIN,
    HEAD,
    LEARNER,
    PLAIN,
    SADR,
    SIGNOFF,
    act,
    call,
    create,
    env,
    launch,
    outbox,
    payload,
    world,
)

FIXTURES = Path(__file__).resolve().parents[3].parent / "web" / "tests" / "fixtures" / "mka-campaigns"
DUMP = os.environ.get("MKA_DUMP_CONTRACT") == "1"


def _emit(name: str, resp, status: int = 200) -> None:
    assert resp.status_code == status, resp.text
    body = resp.json()
    if isinstance(body, dict) and isinstance(body.get("sample_html"), str):
        body["sample_html"] = "<html>"  # the email has its own tests
    text = json.dumps({"status": status, "body": body}, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    text = re.sub(r"campaign_[0-9a-f]{8}-[0-9a-f-]{27}", "campaign_0", text)
    text = re.sub(r'("(?:created_at|updated_at)": )"[^"]*"', r'\1"2027-01-05T15:00:00"', text)
    target = FIXTURES / f"{name}.json"
    if DUMP:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    else:
        assert target.exists(), f"missing contract fixture {name}.json (run with MKA_DUMP_CONTRACT=1)"
        assert target.read_text() == text, f"contract fixture {name}.json drifted from the API response"


@pytest.mark.asyncio
async def test_dump_campaigns(db, world, outbox, monkeypatch):  # noqa: F811  (pytest fixtures imported from another test module)
    for name, uid in (("access_admin", ADMIN), ("access_head", HEAD), ("access_viewer", SADR), ("access_none", LEARNER)):
        _emit(name, await call(db, uid, "GET", "/access"))
    _emit("courses", await call(db, ADMIN, "GET", "/courses"))
    _emit("preview", await call(db, ADMIN, "POST", "/preview", payload(course_ids=[PLAIN, SIGNOFF])))

    drafted = await create(db, HEAD, name="Taleem team")
    pending = await act(db, HEAD, drafted, "submit")
    _emit("detail_pending", pending)
    draft = await create(db, course_ids=[PLAIN, SIGNOFF])
    _emit("detail_draft", await call(db, ADMIN, "GET", f"/{draft['campaign_uuid']}"))
    _emit("err_409_count_changed", await act(db, ADMIN, draft, "launch", expected_count=1), 409)
    db.expunge_all()  # the refusal rolled back; each real request has its own session, this test shares one
    live = await launch(db, draft)
    _emit("err_409_stale_version", await act(db, ADMIN, draft, "pause"), 409)
    db.expunge_all()
    _emit("list", await call(db, ADMIN, "GET", "/"))

    db.add(MkaAutomationSendLog(
        org_id=1, kind="campaign", dedupe_key="campaign:2027-01-05:t1@mkausa.org", status="failed", error="SMTPError",
        subject="s", to_email="t1@mkausa.org", intended_email="t1@mkausa.org", created_at=datetime(2027, 1, 5, 15, 0)))
    await db.commit()
    _emit("results", await call(db, ADMIN, "GET", f"/{live['campaign_uuid']}/results"))
    monkeypatch.setenv("MKA_AUTOMATION_SEND_DELAY_SECONDS", "0")
    monkeypatch.setattr(campaign_run, "current_instant", lambda: datetime(2027, 1, 5, 17, tzinfo=timezone.utc))
    monkeypatch.setattr(campaign_run, "SEND_NOW_MAX_SENDS", 1)
    _emit("send_now", await call(db, ADMIN, "POST", f"/{live['campaign_uuid']}/send-now", {}))
    assert [m["to"] for m in outbox] == ["t2@mkausa.org"]  # one real send, recorded by the stub; t1 failed today
    _emit("detail_ended", await act(db, ADMIN, live, "cancel"))
