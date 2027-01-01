"""MKA fork: BYOK through the real AI routers. An API token never reaches a user's key or the server's.

Auth is upstream's real resolver; only the token lookup in the database is replaced. Fake keys, mock provider.

Upstream's ``v1_router`` already refuses tokens on ``/ai/*``. Each case runs there AND on the bare AI router without that
gate, which is where the BYOK refusal itself has to hold (token-reachable AI paths, or upstream relaxing the gate)."""

# ruff: noqa: F811 - the fixtures imported from test_byok are redefined as test arguments
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.core.events.database import get_db_session
from src.core.middleware.ai_credits import AICreditsHeaderMiddleware
from src.routers import landing, seo
from src.routers.ai import courseplanning, magicblocks, quiz
from src.security.auth import get_authenticated_user, get_current_user
from src.services.mka.byok import model as byok_model
from src.tests.services.mka.test_byok import _save, auth_of, byok_env, http, on, user_key  # noqa: F401

TOKEN = {"Authorization": "Bearer lh_FAKE"}
MESSAGE = "AI features need a signed-in user; API tokens can't use AI keys"
QUIZ = {"questions": [{"question": "Q?", "type": "multiple_choice", "response_type": "single",
                       "answers": [{"answer": "a", "correct": True}, {"answer": "b", "correct": False}]}]}


@pytest.fixture(autouse=True)
def _no_limits():
    with patch("src.security.features_utils.usage.reserve_ai_credit", new=AsyncMock()), \
         patch("src.security.features_utils.usage.refund_ai_credit", new=AsyncMock()), \
         patch("src.services.security.rate_limiting.enforce_ai_rate_limit"), \
         patch.object(quiz, "enforce_ai_rate_limit"), \
         patch.object(quiz, "require_org_create_permission", new=AsyncMock()), \
         patch.object(courseplanning, "require_org_create_permission", new=AsyncMock()), \
         patch.object(courseplanning, "create_course_planning_session",
                      return_value=SimpleNamespace(session_uuid="s", planning_iteration_count=0, message_history=[],
                                                   current_plan=None, language="en", org_id=1, user_id=1)), \
         patch.object(magicblocks, "check_resource_access", new=AsyncMock()):
        yield


@pytest.fixture
def server_model(monkeypatch):
    mock = MagicMock(side_effect=AssertionError("server key used"))
    monkeypatch.setattr(byok_model, "build_native_model", mock)
    return mock


def _token_for(user_id, org):
    """An API token whose own id (and creator) is a member's user id."""
    row = SimpleNamespace(id=user_id, token_uuid="apitoken_x", name="t", org_id=org.id,
                          rights={"courses": {"action_create": True}}, created_by_user_id=user_id)
    return patch("src.services.api_tokens.api_tokens.validate_api_token_for_auth", new=AsyncMock(return_value=row))


def _client(db, user=None, gate=True):
    from src.router import require_authenticated_user, v1_router

    app = FastAPI()
    app.add_middleware(AICreditsHeaderMiddleware)
    if gate:
        app.include_router(v1_router)
    else:
        for router in (quiz.router, courseplanning.router, magicblocks.router):
            app.include_router(router, prefix="/api/v1/ai")
    app.dependency_overrides[get_db_session] = lambda: db
    if user is not None:
        for dependency in (get_current_user, get_authenticated_user, require_authenticated_user):
            app.dependency_overrides[dependency] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


def _assert_refused(r, gate, caplog=None):
    if gate:
        assert r.status_code == 403, r.text
    elif caplog is None:
        assert MESSAGE.split(";")[0] in r.text, (r.status_code, r.text)
    else:
        # Streams: upstream's services may re-wrap the error and show a generic message; the refusal is the cause.
        assert '"type": "error"' in r.text and f"ByokError: {MESSAGE}" in caplog.text, r.text


GATES = pytest.mark.parametrize("gate", [True, False], ids=["v1_router", "ungated"])


QUIZ_URL = "/api/v1/ai/quiz/generate"


@GATES
@pytest.mark.parametrize("member", ["member-with-key", "admin-without-key"])
async def test_api_token_quiz_is_refused(db, org, admin_user, regular_user, http, on, server_model, member, gate):
    http.tool_args = QUIZ
    if member == "member-with-key":
        await _save(db, regular_user.id)
        uid = regular_user.id
    else:
        uid = admin_user.id
    with _token_for(uid, org):
        async with _client(db, gate=gate) as client:
            r = await client.post(QUIZ_URL, json={"org_id": org.id, "prompt": "p"}, headers=TOKEN)
    _assert_refused(r, gate)
    assert http.requests == []
    server_model.assert_not_called()


@GATES
async def test_api_token_course_planning_is_refused(db, org, admin_user, http, on, server_model, caplog, gate):
    await _save(db, admin_user.id)
    with _token_for(admin_user.id, org):
        async with _client(db, gate=gate) as client:
            r = await client.post("/api/v1/ai/courseplanning/start", json={"org_id": org.id, "prompt": "p"},
                                  headers=TOKEN)
    _assert_refused(r, gate, caplog)
    assert http.requests == []
    server_model.assert_not_called()


@GATES
async def test_api_token_magicblock_is_refused(
    db, org, course, activity, admin_user, http, on, server_model, caplog, gate
):
    await _save(db, admin_user.id)
    session = SimpleNamespace(session_uuid="s", block_uuid="b", activity_uuid=activity.activity_uuid,
                              iteration_count=0, max_iterations=5, current_html=None, message_history=[],
                              revisions=[], user_id=admin_user.id,
                              context=SimpleNamespace(course_title="c", course_description="d", activity_name="a",
                                                      activity_content_summary="s"))
    body = {"activity_uuid": activity.activity_uuid, "block_uuid": "b", "prompt": "p",
            "context": {"course_title": "c", "course_description": "d", "activity_name": "a",
                        "activity_content_summary": "s"}}
    with _token_for(admin_user.id, org), \
            patch.object(magicblocks, "create_magicblock_session", return_value=session):
        async with _client(db, gate=gate) as client:
            r = await client.post("/api/v1/ai/magicblocks/start", json=body, headers=TOKEN)
    _assert_refused(r, gate, caplog)
    assert http.requests == []
    server_model.assert_not_called()


async def test_signed_in_user_with_a_key_uses_it(db, org, admin_user, http, on, server_model):
    http.tool_args = QUIZ
    await _save(db, admin_user.id)
    async with _client(db, admin_user) as client:
        r = await client.post(QUIZ_URL, json={"org_id": org.id, "prompt": "p"})
    assert r.status_code == 200, r.text
    assert [auth_of(q) for q in http.requests] == [user_key("openai")]


# ── /seo and /landing: token-reachable routers; each handler also rejects tokens itself ──


COPY = ("/api/v1/landing/org/{org}/ai/copy", {"text": "Join us"})
SEO = ("/api/v1/seo/ai/suggest", {"org_id": None, "resource_type": "course", "resource_uuid": "course_test"})


@pytest.mark.parametrize("handler_check", [True, False], ids=["handler_check", "mark_only"])
@pytest.mark.parametrize("route", [COPY, SEO], ids=["landing", "seo"])
async def test_api_token_on_seo_and_landing_is_refused(
    db, org, course, admin_user, http, on, server_model, route, handler_check
):
    await _save(db, admin_user.id)
    url, body = route[0].format(org=org.id), dict(route[1])
    if "org_id" in body:
        body["org_id"] = org.id
    # Without the handler's own rejection (and its rights checks), the mark is all that stands.
    skip = [] if handler_check else [
        patch.object(seo, "reject_api_token_access"), patch.object(landing, "reject_api_token_access"),
        patch.object(landing.service, "require_editor", new=AsyncMock()),
        patch.object(seo.seo_service, "get_seo_settings",
                     new=AsyncMock(return_value={"org_id": org.id, "name": "n", "description": "d"})),
    ]
    with _token_for(admin_user.id, org), patch.object(seo, "enforce_ai_rate_limit"), \
            patch.object(landing, "enforce_ai_rate_limit"):
        for p in skip:
            p.start()
        try:
            async with _client(db) as client:
                r = await client.post(url, json=body, headers=TOKEN)
        finally:
            for p in skip:
                p.stop()
    assert r.status_code == 403, r.text
    assert (r.json()["detail"] == MESSAGE) is not handler_check, r.text
    assert http.requests == []
    server_model.assert_not_called()


async def test_signed_in_user_with_a_key_uses_it_on_landing(db, org, admin_user, http, on, server_model):
    http.tool_args = {"text": "Come join us"}
    await _save(db, admin_user.id)
    with patch.object(landing, "enforce_ai_rate_limit"), \
            patch.object(landing.service, "require_editor", new=AsyncMock()):
        async with _client(db, admin_user) as client:
            r = await client.post(COPY[0].format(org=org.id), json=COPY[1])
    assert (r.status_code, r.json()) == (200, {"text": "Come join us"}), r.text
    assert [auth_of(q) for q in http.requests] == [user_key("openai")]
