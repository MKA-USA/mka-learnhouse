"""MKA fork: bring your own AI key (crypto, model builder, zero cost, holder change).

Every key here is fake and every provider call goes to an in-process mock transport."""

import asyncio
import contextlib
import json
import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import httpx2
import pytest
from cryptography.fernet import Fernet
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_byok import MkaUserAiKey, MkaUserAiKeyAudit
from src.db.mka_compliance import MkaComplianceCycle
from src.core.middleware.ai_credits import AICreditsHeaderMiddleware
from src.db.users import User
from src.security import auth, impersonation
from src.security.backoffice import block_backoffice_org_bypass
from src.services.ai import metering, pricing
from src.services.ai.llm import client as llm_client
from src.services.ai.llm import provider as provider_mod
from src.services.ai.llm import routing
from src.services.ai.llm.provider import AINotConfiguredError
from src.services.mka import byok, compliance_import
from src.services.mka.byok import crypto, providers, store, token_request
from src.services.mka.byok import model as byok_model

SERVER_KEY = "sk-server-SERVERKEY000"
HOSTS = {
    "openai": "api.openai.com",
    "fireworks": "api.fireworks.ai",
    "openrouter": "openrouter.ai",
    "anthropic": "api.anthropic.com",
}


def user_key(provider: str) -> str:
    return f"sk-user-FAKE-{provider}-WXYZ"


class Provider:
    """Mock HTTP for all four providers; records each request."""

    def __init__(self):
        self.requests: list[httpx2.Request] = []
        self.status = 200
        self.error_body: dict = {"error": {"message": "bad"}}
        self.tool_args: dict | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx2.Response(self.status, json=self.error_body, headers={"x-should-retry": "false"})
        body = json.loads(request.content)
        model = body["model"]
        if request.url.path == "/v1/responses":
            return self._openai(body)
        if request.url.host == "api.anthropic.com" and body.get("stream"):
            message = {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
                       "stop_reason": None, "usage": {"input_tokens": 1000, "output_tokens": 1}}
            return _sse([
                {"type": "message_start", "message": message},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "OK"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 500}},
                {"type": "message_stop"},
            ])
        if request.url.host == "api.anthropic.com":
            return httpx2.Response(200, json={
                "id": "msg_1", "type": "message", "role": "assistant", "model": model,
                "content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 1000, "output_tokens": 500},
            })
        usage = {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}
        if body.get("stream"):
            chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": model}
            events = [
                {**chunk, "provider": "x",
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": "OK"}}]},
                {**chunk, "provider": "x",
                 "choices": [{"index": 0, "delta": {}, "finish_reason": "stop", "native_finish_reason": "stop"}],
                 "usage": usage},
            ]
            return _sse(events)
        message: dict = {"role": "assistant", "content": "OK"}
        finish = "stop"
        if self.tool_args is not None:
            name = body["tools"][0]["function"]["name"]
            message = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": name, "arguments": json.dumps(self.tool_args)}}
            ]}
            finish = "tool_calls"
        return httpx2.Response(200, json={
            "id": "c1", "object": "chat.completion", "created": 1, "model": model, "usage": usage, "provider": "x",
            "choices": [{"index": 0, "message": message, "finish_reason": finish, "native_finish_reason": finish}],
        })


    def _openai(self, body: dict) -> httpx2.Response:
        """OpenAI's Responses API."""
        if self.tool_args is not None:
            item = {"type": "function_call", "id": "fc_1", "call_id": "t1", "name": body["tools"][0]["name"],
                    "arguments": json.dumps(self.tool_args), "status": "completed"}
        else:
            item = {"type": "message", "id": "m1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "OK", "annotations": []}]}
        response = {
            "id": "resp_1", "object": "response", "created_at": 1, "model": body["model"], "status": "completed",
            "output": [item], "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=response)
        running = {**response, "status": "in_progress", "output": [], "usage": None}
        added = {**item, "status": "in_progress", "content": []}
        return _sse([
            {"type": "response.created", "response": running},
            {"type": "response.output_item.added", "output_index": 0, "item": added},
            {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "item_id": "m1",
             "delta": "OK", "logprobs": []},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": response},
        ])


def _sse(events: list[dict]) -> httpx2.Response:
    chat = "type" not in events[0]
    if not chat:
        events = [{"sequence_number": i, **e} for i, e in enumerate(events)]
    text = "".join(("" if chat else f"event: {e['type']}\n") + f"data: {json.dumps(e)}\n\n" for e in events)
    if chat:
        text += "data: [DONE]\n\n"
    return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})


def auth_of(request: httpx2.Request) -> str:
    return request.headers.get("x-api-key") or request.headers["authorization"].removeprefix("Bearer ")


@pytest.fixture(autouse=True)
def byok_env(monkeypatch, engine):
    monkeypatch.setenv(crypto.ENV, Fernet.generate_key().decode())
    monkeypatch.setenv("MKA_BYOK_ENABLED", "1")
    # A server OpenAI-style base URL must never receive a user's key.
    monkeypatch.setenv("OPENAI_BASE_URL", "https://server-proxy.invalid/v1")
    cfg = SimpleNamespace(
        provider="openai", api_key=SERVER_KEY, base_url="https://server.invalid/v1", gemini_api_key=None,
        model_fast=None, model_standard=None, model_pro=None,
    )
    monkeypatch.setattr(provider_mod, "get_learnhouse_config", lambda: SimpleNamespace(ai_config=cfg, site_name="LH"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(byok_model, "_session_factory", lambda: factory)
    # install() wraps these; put upstream's own back after each test.
    for owner, name in ((auth, "api_token_user_from"), (auth, "validate_backoffice_api_token"),
                        (AICreditsHeaderMiddleware, "__call__")):
        monkeypatch.setattr(owner, name, getattr(owner, name))
    previous = routing.get_model_builder(), metering.get_usage_hook()
    routing.set_model_builder(None)
    metering.set_usage_hook(None)
    yield
    routing.set_model_builder(previous[0])
    metering.set_usage_hook(previous[1])


@pytest.fixture
def http(monkeypatch):
    mock = Provider()
    clients: list = []

    def client():
        c = httpx2.AsyncClient(transport=httpx2.MockTransport(mock))
        clients.append(c)
        return c

    monkeypatch.setattr(providers, "_http_client", client)
    return mock


@pytest.fixture
def on():
    assert byok.install() is True


def meter_for(org, user_id, feature="quiz_generation"):
    return metering.use_meter(metering.Meter(feature=feature, org_id=org.id, user_id=user_id))


async def ask(model_name="gemini-3.5-flash", **kw):
    return await llm_client.generate(model_name=model_name, user_prompt="hi", system_prompt="be brief", **kw)


# ── crypto ──────────────────────────────────────────────────────────────────


def test_crypto_roundtrip():
    token = crypto.encrypt("sk-abc123456")
    assert "sk-abc" not in token and crypto.decrypt(token) == "sk-abc123456"


@pytest.mark.parametrize("value", [None, "", "not-a-fernet-key"])
def test_crypto_refuses_without_a_valid_env_key(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(crypto.ENV)
    else:
        monkeypatch.setenv(crypto.ENV, value)
    assert crypto.is_configured() is False
    with pytest.raises(crypto.KeyCryptoError):
        crypto.encrypt("sk-abc123456")
    with pytest.raises(crypto.KeyCryptoError):
        crypto.decrypt("anything")


# ── install ─────────────────────────────────────────────────────────────────


def test_off_by_default_installs_nothing(monkeypatch):
    monkeypatch.delenv("MKA_BYOK_ENABLED")
    assert byok.install() is False
    assert routing.get_model_builder() is None and metering.get_usage_hook() is None
    assert type(provider_mod.build_model("gpt-x").wrapped).__name__ == "OpenAIChatModel"


def test_on_always_routes_and_chains_the_previous_usage_hook(on):
    seen = []
    metering.set_usage_hook(lambda u, p, d: seen.append(u))
    byok.install()
    byok.install()  # idempotent
    usage = pricing.Usage(model="m")
    metering.get_usage_hook()(usage, None, None)
    assert seen == [usage]
    model = provider_mod.build_model("gpt-x")  # no meter at all: still not the server model
    assert isinstance(model.wrapped, byok_model.ByokModel)


# ── key present ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider", list(HOSTS))
async def test_user_key_is_used_never_the_server_key(db, org, regular_user, http, on, provider):
    await store.save_key(db, regular_user.id, provider=provider, api_key=user_key(provider), model=None)
    with meter_for(org, regular_user.id):
        assert await ask(temperature=0.5) == "OK"
    (request,) = http.requests
    assert request.url.host == HOSTS[provider]
    assert auth_of(request) == user_key(provider)
    body = json.loads(request.content)
    assert body["model"] == providers.DEFAULT_MODELS[provider]["standard"]
    # Anthropic refuses sampling parameters; pydantic-ai drops them for OpenAI reasoning models.
    assert ("temperature" in body) is (provider in ("fireworks", "openrouter"))
    assert SERVER_KEY not in str(request.headers)


async def test_chosen_model_wins_and_tiers_map(db, org, regular_user, http, on):
    from src.services.ai.llm.tiers import model_for_tier

    await store.save_key(db, regular_user.id, provider="openai", api_key=user_key("openai"), model=None)
    with meter_for(org, regular_user.id):
        await ask(model_for_tier("fast"))
    assert json.loads(http.requests[-1].content)["model"] == providers.DEFAULT_MODELS["openai"]["fast"]
    await store.save_key(db, regular_user.id, provider="openai", api_key=user_key("openai"), model="my-model")
    with meter_for(org, regular_user.id):
        await ask(model_for_tier("fast"))
    assert json.loads(http.requests[-1].content)["model"] == "my-model"


@pytest.mark.parametrize("provider", list(HOSTS))
async def test_streaming_uses_the_user_key(db, org, regular_user, http, on, provider):
    await store.save_key(db, regular_user.id, provider=provider, api_key=user_key(provider), model=None)
    with meter_for(org, regular_user.id):
        chunks = [c async for c in llm_client.generate_stream(model_name="x", user_prompt="hi")]
    assert "".join(chunks) == "OK"
    assert auth_of(http.requests[0]) == user_key(provider)


async def test_structured_output(db, org, regular_user, http, on):
    class Out(BaseModel):
        title: str

    http.tool_args = {"title": "t"}
    await store.save_key(db, regular_user.id, provider="openai", api_key=user_key("openai"), model=None)
    with meter_for(org, regular_user.id):
        assert (await ask(output_type=Out)).title == "t"


async def test_one_model_instance_never_carries_a_key_to_the_next_user(db, org, admin_user, regular_user, http, on):
    from pydantic_ai import Agent

    await store.save_key(db, admin_user.id, provider="openai", api_key="sk-admin-FAKE-1111", model=None)
    await store.save_key(db, regular_user.id, provider="openai", api_key="sk-other-FAKE-2222", model=None)
    agent = Agent(provider_mod.build_model("x"))
    for user in (admin_user, regular_user):
        with meter_for(org, user.id):
            await agent.run("hi")
    assert [auth_of(r) for r in http.requests] == ["sk-admin-FAKE-1111", "sk-other-FAKE-2222"]


# ── no key ──────────────────────────────────────────────────────────────────


async def test_no_key_non_admin_is_blocked(db, org, regular_user, http, on):
    with meter_for(org, regular_user.id), pytest.raises(byok_model.ByokError) as e:
        await ask()
    assert e.value.status_code == 403 and isinstance(e.value, AINotConfiguredError)
    assert str(e.value).startswith("Add your own AI key to use AI features: ")
    assert str(e.value).endswith("/account/ai-key")
    assert http.requests == []


async def test_no_key_non_admin_stream_is_blocked(org, regular_user, http, on):
    with meter_for(org, regular_user.id), pytest.raises(byok_model.ByokError):
        async for _ in llm_client.generate_stream(model_name="x", user_prompt="hi"):
            pass
    assert http.requests == []


async def _server_call(org, user_id):
    """The server model is the real configured one; only note that it was chosen."""
    with meter_for(org, user_id):
        model = byok_model.ByokModel("gpt-x")
        resolved = await model._ensure()
        assert metering.current_meter().minimum is None and byok_model.BYOK_FLAG not in metering.current_meter().meta
        return resolved


async def test_org_admin_without_key_uses_the_server_model(org, admin_user, on):
    resolved = await _server_call(org, admin_user.id)
    assert resolved.provider is None and resolved.model.client.api_key == SERVER_KEY


async def test_admin_of_another_org_is_blocked(other_org, admin_user, on):
    with meter_for(other_org, admin_user.id), pytest.raises(byok_model.ByokError):
        await byok_model.ByokModel("gpt-x")._ensure()


async def test_backoffice_staff_uses_the_server_model(db, org, regular_user, on):
    row = await db.get(User, regular_user.id)
    row.is_backoffice_staff = True
    db.add(row)
    await db.commit()
    block_backoffice_org_bypass(regular_user.id, "/api/v1/ai/x")  # what auth does on every non-console request
    assert (await _server_call(org, regular_user.id)).provider is None


@pytest.mark.parametrize("meter_user", ["no-meter", None])
async def test_missing_meter_or_user_is_blocked(org, admin_user, http, on, meter_user):
    ctx = contextlib.nullcontext() if meter_user == "no-meter" else meter_for(org, None)
    with ctx, pytest.raises(byok_model.ByokError):
        await ask()
    assert http.requests == []


async def test_impersonation_is_blocked(org, admin_user, on, monkeypatch):
    monkeypatch.setattr(impersonation, "is_impersonating", lambda: True)
    monkeypatch.setattr(byok_model, "is_impersonating", lambda: True)
    with meter_for(org, admin_user.id), pytest.raises(byok_model.ByokError):
        await ask()


@pytest.mark.parametrize("broken", ["wrong-env-key", "no-env-key", "garbage-row"])
async def test_undecryptable_key_fails_closed_even_for_admins(db, org, admin_user, http, on, monkeypatch, broken):
    await store.save_key(db, admin_user.id, provider="openai", api_key=user_key("openai"), model=None)
    if broken == "wrong-env-key":
        monkeypatch.setenv(crypto.ENV, Fernet.generate_key().decode())
    elif broken == "no-env-key":
        monkeypatch.delenv(crypto.ENV)
    else:
        row = await store.get_key(db, admin_user.id)
        row.key_ciphertext = "garbage"
        db.add(row)
        await db.commit()
    with meter_for(org, admin_user.id), pytest.raises(byok_model.ByokError):
        await ask()
    assert http.requests == []


# ── provider refuses the key ────────────────────────────────────────────────


@pytest.mark.parametrize("provider,stream", [("openai", False), ("anthropic", False), ("fireworks", True)])
async def test_401_records_invalid_key_and_hides_the_body(db, org, regular_user, http, on, caplog, provider, stream):
    key = user_key(provider)
    http.status, http.error_body = 401, {"error": {"message": f"Incorrect API key {key} RAWBODY"}}
    await store.save_key(db, regular_user.id, provider=provider, api_key=key, model=None)
    caplog.set_level(logging.DEBUG)
    with meter_for(org, regular_user.id), pytest.raises(byok_model.ByokError) as e:
        if stream:
            async for _ in llm_client.generate_stream(model_name="x", user_prompt="hi"):
                pass
        else:
            await ask()
    assert str(e.value) == f"Your AI key was rejected by {providers.LABELS[provider]}"
    chain = e.value.__context__
    assert e.value.__cause__ is None and (chain is None or key not in str(chain))
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith(("openai", "anthropic", "httpcore"))]
    assert not any(key in m for m in ours)
    await db.rollback()
    row = (await db.execute(select(MkaUserAiKey).execution_options(populate_existing=True))).scalars().one()
    assert row.last_error == "invalid_key"


async def test_other_provider_errors_never_echo_the_key(db, org, regular_user, http, on):
    key = user_key("openai")
    http.status, http.error_body = 404, {"error": {"message": f"no such model for {key}"}}
    await store.save_key(db, regular_user.id, provider="openai", api_key=key, model=None)
    with meter_for(org, regular_user.id), pytest.raises(Exception) as e:
        await ask()
    assert key not in str(e.value)


@pytest.mark.parametrize("status,code", [
    (200, None), (401, "invalid_key"), (404, "invalid_model"), (402, "quota_exceeded"), (418, "provider_error"),
])
async def test_verify_key_codes(http, status, code):
    http.status = status
    assert await providers.verify_key("openai", user_key("openai"), "gpt-x") == code
    assert auth_of(http.requests[0]) == user_key("openai")


# ── cost and credits ────────────────────────────────────────────────────────


@pytest.mark.parametrize("stream", [False, True])
async def test_user_key_call_costs_the_org_nothing(db, org, regular_user, http, on, ai_credit_spy, stream):
    await store.save_key(db, regular_user.id, provider="openai", api_key=user_key("openai"), model="unpriced-model")
    async with metering.charge("quiz_generation", org_id=org.id, db=db, user_id=regular_user.id):
        if stream:
            async for _ in llm_client.generate_stream(model_name="x", user_prompt="hi"):
                pass
        else:
            await ask()
    meter = ai_credit_spy.last
    assert meter.usages and meter.cost_usd == 0 and meter.credits == 0
    assert sum(a for _, a in ai_credit_spy.refunded) == sum(a for _, a in ai_credit_spy.reserved)


async def test_admin_on_the_server_key_is_charged_as_before(db, org, admin_user, http, on, ai_credit_spy):
    server = provider_mod.build_native_model("gpt-x")
    server.client._client = providers._http_client()
    with patch.object(byok_model, "build_native_model", lambda name: server):
        async with metering.charge("quiz_generation", org_id=org.id, db=db, user_id=admin_user.id):
            await ask("gpt-x")
    assert auth_of(http.requests[0]) == SERVER_KEY
    meter = ai_credit_spy.last
    assert meter.cost_usd > 0 and meter.credits >= pricing.estimate_credits("quiz_generation") > 0


# ── office holder change ────────────────────────────────────────────────────


OFFICE_EMAIL = "tabligh.albany@mkausa.org"


async def _office(db, user):
    row = await db.get(User, user.id)
    row.email = OFFICE_EMAIL
    db.add(row)
    await db.commit()


def _row(name, **kw):
    return {"email": OFFICE_EMAIL, "department": None, "level": "local", "majlis": "Zion",
            "role_title": "Qaid", "person_name": name, **kw}


async def _cycle(db, org, label):
    cycle = MkaComplianceCycle(org_id=org.id, label=label, starts_on=date(2026, 11, 1), deadline_on=date(2026, 12, 1))
    db.add(cycle)
    await db.commit()
    await db.refresh(cycle)
    return cycle


async def _has_key(db, user_id):
    return await store.get_key(db, user_id) is not None


async def _save(db, user_id):
    await store.save_key(db, user_id, provider="openai", api_key=user_key("openai"), model=None)


async def test_holder_change_clears_the_key_and_audits_without_names(db, org, regular_user):
    await _office(db, regular_user)
    cycle = await _cycle(db, org, "2026-27")
    await compliance_import.import_expected(db, org.id, cycle, [_row("Old Holder")])
    await _save(db, regular_user.id)
    # same holder (spacing/case differs), and a dry run of a new one: kept
    await compliance_import.import_expected(db, org.id, cycle, [_row("old  holder")])
    await compliance_import.import_expected(db, org.id, cycle, [_row("New Holder")], dry_run=True)
    assert await _has_key(db, regular_user.id)
    await compliance_import.import_expected(db, org.id, cycle, [_row("New Holder")], actor_user_id=1)
    assert not await _has_key(db, regular_user.id)
    audits = (await db.execute(select(MkaUserAiKeyAudit).order_by(MkaUserAiKeyAudit.id))).scalars().all()
    last = audits[-1]
    assert (last.action, last.actor_user_id, last.user_id) == ("byok_key_cleared_holder_change", 1, regular_user.id)
    assert (last.provider, last.key_last4) == ("openai", "WXYZ")
    assert "Holder" not in str([a.model_dump() for a in audits])


async def test_holder_change_across_cycles_clears_the_key(db, org, regular_user):
    await _office(db, regular_user)
    first = await _cycle(db, org, "2025-26")
    await compliance_import.import_expected(db, org.id, first, [_row("Old Holder")])
    await _save(db, regular_user.id)
    await compliance_import.import_expected(db, org.id, await _cycle(db, org, "2026-27"), [_row("Old Holder")])
    assert await _has_key(db, regular_user.id)
    await compliance_import.import_expected(db, org.id, await _cycle(db, org, "2027-28"), [_row("New Holder")])
    assert not await _has_key(db, regular_user.id)


def test_streaming_error_message_passes_byok_refusal_through():
    from src.services.ai.llm.errors import ai_error_message
    from src.services.mka.byok.model import ByokError

    assert ai_error_message(ByokError("Add your own AI key to use AI features"), "generic") == \
        "Add your own AI key to use AI features"
    assert ai_error_message(RuntimeError("boom"), "generic") == "generic"


async def test_holder_change_never_deletes_a_personal_accounts_key(db, org, regular_user):
    user = await db.get(User, regular_user.id)
    user.email = "john.smith@mkausa.org"
    db.add(user)
    await db.commit()
    cycle = await _cycle(db, org, "2026-27")
    await compliance_import.import_expected(db, org.id, cycle, [_row("Old Holder", email=user.email)])
    await _save(db, regular_user.id)
    await compliance_import.import_expected(db, org.id, cycle, [_row("New Holder", email="john.smith@mkausa.org")])
    assert await _has_key(db, regular_user.id)


# ── security review ─────────────────────────────────────────────────────────


async def test_resolved_repr_holds_no_key(db, org, regular_user, http, on):
    await _save(db, regular_user.id)
    with meter_for(org, regular_user.id):
        resolved = await byok_model.ByokModel("x")._ensure()
    assert resolved.secret and resolved.ciphertext
    for secret in (resolved.secret, resolved.ciphertext):
        assert secret not in repr(resolved)


async def test_model_instances_have_distinct_cache_keys(on):
    assert byok_model.ByokModel("x")._cache_key != byok_model.ByokModel("x")._cache_key


async def test_concurrent_users_on_one_model_each_send_their_own_key(
    db, org, admin_user, regular_user, monkeypatch, on
):
    from pydantic_ai import Agent

    mock, both_in, seen = Provider(), asyncio.Event(), []

    async def handler(request):
        seen.append(request)
        if len(seen) == 2:
            both_in.set()
        await asyncio.wait_for(both_in.wait(), 5)  # both calls are in flight at once
        return mock(request)

    monkeypatch.setattr(
        providers, "_http_client", lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )
    keys = {admin_user.id: "sk-admin-FAKE-1111", regular_user.id: "sk-other-FAKE-2222"}
    for uid, key in keys.items():
        await store.save_key(db, uid, provider="openai", api_key=key, model=None)
    agent = Agent(provider_mod.build_model("x"))

    async def run(uid):
        with meter_for(org, uid):
            await agent.run(f"prompt-of-{uid}")

    await asyncio.gather(*(run(uid) for uid in keys))
    for uid, key in keys.items():
        [request] = [r for r in seen if f"prompt-of-{uid}".encode() in r.content]
        assert auth_of(request) == key


@pytest.mark.parametrize("status,reason", [(402, "out of credit"), (403, "not allowed"), (429, "rate limited")])
@pytest.mark.parametrize("stream", [False, True])
async def test_a_refused_user_key_says_so_in_our_words(db, org, regular_user, http, on, status, reason, stream):
    from src.services.ai.llm.errors import ai_error_message

    http.status = status
    await _save(db, regular_user.id)
    with meter_for(org, regular_user.id), pytest.raises(byok_model.ByokError) as exc:
        if stream:
            [c async for c in llm_client.generate_stream(model_name="x", user_prompt="hi")]
        else:
            await ask()
    message = f"Your OpenAI key was refused: {reason}"
    assert ai_error_message(exc.value, "generic") == message


async def test_a_key_marked_invalid_is_refused_without_a_provider_call(db, org, regular_user, http, on):
    await _save(db, regular_user.id)
    row = await store.get_key(db, regular_user.id)
    await store.set_error(db, regular_user.id, row.key_ciphertext, "invalid_key")
    with meter_for(org, regular_user.id), pytest.raises(byok_model.ByokError) as exc:
        await ask()
    assert str(exc.value) == "Your saved OpenAI key was rejected; update it"
    assert http.requests == []


async def test_the_shared_client_never_replays_a_cookie():
    seen = []

    def handler(request):
        seen.append(request.headers.get("cookie"))
        return httpx2.Response(200, headers={"set-cookie": "session=user-a; Path=/"})

    async with providers._new_client(transport=httpx2.MockTransport(handler)) as client:
        await client.get("https://api.openai.com/v1/x")
        await client.get("https://api.openai.com/v1/x")
    assert seen == [None, None]


@pytest.mark.parametrize("header,marked", [
    ("Bearer lh_abc", True), ("bearer LH_SA_abc", True), ("Bearer eyJ.session", False), (None, False),
])
async def test_the_token_mark_is_set_per_request_and_reset(on, header, marked):
    seen = []

    async def app(scope, receive, send):
        seen.append(token_request.is_token_request())

    headers = [(b"authorization", header.encode())] if header else []
    await AICreditsHeaderMiddleware(app)({"type": "http", "headers": headers}, None, None)
    assert seen == [marked] and token_request.is_token_request() is False


# ── holder history, org scope, erasure ──────────────────────────────────────


async def test_clearing_the_roster_clears_office_keys_only(db, org, admin_user, regular_user):
    await _office(db, regular_user)
    cycle = await _cycle(db, org, "2026-27")
    rows = [_row("Old Holder"), _row("Admin Person", email="admin@test.com", role_title="Nazim")]
    await compliance_import.import_expected(db, org.id, cycle, rows)
    await _save(db, regular_user.id)
    await _save(db, admin_user.id)
    assert await compliance_import.clear_expected(db, org.id, cycle, actor_user_id=1) == 2
    assert not await _has_key(db, regular_user.id) and await _has_key(db, admin_user.id)
    last = (await db.execute(select(MkaUserAiKeyAudit).order_by(MkaUserAiKeyAudit.id.desc()))).scalars().first()
    assert (last.action, last.actor_user_id, last.user_id) == (store.CLEARED_HOLDER_CHANGE, 1, regular_user.id)


async def test_an_office_key_with_no_earlier_roster_row_is_cleared_on_import(db, org, regular_user):
    await _office(db, regular_user)
    await _save(db, regular_user.id)
    await compliance_import.import_expected(db, org.id, await _cycle(db, org, "2026-27"), [_row("Holder")])
    assert not await _has_key(db, regular_user.id)


async def test_another_orgs_import_leaves_the_key(db, org, other_org, regular_user):
    await _office(db, regular_user)
    await _save(db, regular_user.id)
    cycle = await _cycle(db, other_org, "2026-27")
    await compliance_import.import_expected(db, other_org.id, cycle, [_row("Holder")])
    await compliance_import.clear_expected(db, other_org.id, cycle)
    assert await _has_key(db, regular_user.id) and await store.get_epoch(db, regular_user.id) == 0


async def test_anonymise_leaves_no_key_and_no_key_digits(db, org, admin_user, regular_user):
    from src.services.users.mka_profile import delete_profile

    await _save(db, regular_user.id)
    await _save(db, admin_user.id)
    await delete_profile(db, regular_user.id)
    await db.commit()
    assert not await _has_key(db, regular_user.id) and await _has_key(db, admin_user.id)
    rows = (await db.execute(select(MkaUserAiKeyAudit).order_by(MkaUserAiKeyAudit.id))).scalars().all()
    mine = [(r.action, r.key_last4) for r in rows if r.user_id == regular_user.id]
    assert mine == [(store.SAVED, ""), (store.ERASED, "")]
    assert [r.key_last4 for r in rows if r.user_id == admin_user.id] == ["WXYZ"]


async def test_every_clear_path_bumps_the_epoch(db, org, regular_user):
    uid = regular_user.id
    for n, clear in enumerate((
        lambda: store.delete_key(db, uid),
        lambda: store.clear_key_for_user(db, uid, None),
        lambda: store.clear_keys_for_emails(db, org.id, ["regular@test.com"], None),
        lambda: store.erase_user(db, uid),
    ), start=1):
        await clear()
        await db.commit()
        assert await store.get_epoch(db, uid) == n
