"""MKA fork: /mka/profile/ai-key over HTTP. Fake keys; the provider check is mocked."""

import logging
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlmodel import select

from src.core.events.database import get_db_session
from src.db.mka_byok import MkaUserAiKey, MkaUserAiKeyAudit
from src.db.users import APITokenUser, User
from src.routers import mka_ai_key as r
from src.routers import mka_profile
from src.security.auth import get_authenticated_user
from src.services.mka.byok import crypto, providers

KEY = "sk-fake-ROUTERSECRET-9999"
BODY = {"provider": "anthropic", "key": KEY}


@pytest.fixture
def verify(monkeypatch):
    mock = AsyncMock(return_value=None)
    monkeypatch.setattr(providers, "verify_key", mock)
    monkeypatch.setattr(r, "check_rate_limit", lambda *a, **k: (True, 1, 600))
    monkeypatch.setenv(crypto.ENV, Fernet.generate_key().decode())
    return mock


@pytest.fixture
def caller(regular_user):
    return {"user": regular_user}


@pytest.fixture
async def http(db, caller):
    app = FastAPI()
    app.include_router(mka_profile.router, prefix="/api/v1/mka/profile")
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_authenticated_user] = lambda: caller["user"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


URL = "/api/v1/mka/profile/ai-key"


async def test_put_get_delete_never_expose_the_key(http, db, regular_user, verify, caplog):
    caplog.set_level(logging.DEBUG)
    put = await http.put(URL, json=BODY)
    assert put.status_code == 200, put.text
    assert put.json()["last4"] == "9999" and put.json()["has_key"] is True
    verify.assert_awaited_once_with("anthropic", KEY, providers.DEFAULT_MODELS["anthropic"]["standard"])
    row = (await db.execute(select(MkaUserAiKey))).scalars().one()
    assert KEY not in row.key_ciphertext and crypto.decrypt(row.key_ciphertext) == KEY
    got = await http.get(URL)
    assert got.json()["provider"] == "anthropic" and got.json()["is_office_account"] is False
    assert got.headers["cache-control"] == "private, no-store"
    gone = await http.delete(URL)
    assert gone.json()["has_key"] is False
    audits = (await db.execute(select(MkaUserAiKeyAudit).order_by(MkaUserAiKeyAudit.id))).scalars().all()
    assert [(a.action, a.actor_user_id, a.key_last4) for a in audits] == [
        ("byok_key_saved", regular_user.id, "9999"), ("byok_key_removed", regular_user.id, "9999"),
    ]
    for text in (put.text, got.text, gone.text, caplog.text, str([a.model_dump() for a in audits])):
        assert KEY not in text and "ROUTERSECRET" not in text


@pytest.mark.parametrize("body", [
    f'"{KEY}"',
    f'{{"provider": "nope", "key": "{KEY}"}}',
    f'{{"provider": "openai", "key": ["{KEY}"]}}',
    f'{{"provider": "openai", "key": "{KEY}", "model": "{KEY}"}}',
    f'{{"provider": "openai", "key": "{KEY}", "model": 5}}',
    f'{{"provider": "openai", "key": "{KEY} x"}}',
    f"not json {KEY}",
])
async def test_invalid_bodies_are_422_without_echo(http, verify, body):
    res = await http.put(URL, content=body, headers={"content-type": "application/json"})
    assert res.status_code == 422 and "ROUTERSECRET" not in res.text
    verify.assert_not_awaited()


async def test_failed_check_saves_nothing(http, db, verify):
    verify.return_value = "invalid_key"
    res = await http.put(URL, json=BODY)
    assert res.status_code == 422 and res.json()["detail"] == r.VERIFY_MESSAGES["invalid_key"]
    assert (await db.execute(select(MkaUserAiKey))).scalars().all() == []


async def test_no_encryption_env_is_503_before_any_provider_call(http, verify, monkeypatch):
    monkeypatch.delenv(crypto.ENV)
    res = await http.put(URL, json=BODY)
    assert res.status_code == 503 and "not configured" in res.json()["detail"]
    verify.assert_not_awaited()


async def test_put_is_rate_limited_and_fails_closed(http, verify, monkeypatch):
    monkeypatch.setattr(r, "check_rate_limit", lambda *a, **k: (False, 5, 30))
    res = await http.put(URL, json=BODY)
    assert res.status_code == 429 and res.headers["retry-after"] == "30"

    def down(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(r, "check_rate_limit", down)
    assert (await http.put(URL, json=BODY)).status_code == 503
    verify.assert_not_awaited()


@pytest.mark.parametrize("method", ["get", "put", "delete"])
async def test_api_token_caller_is_rejected(http, caller, verify, method):
    caller["user"] = APITokenUser(id=2, org_id=1, created_by_user_id=2)
    res = await getattr(http, method)(URL, **({"json": BODY} if method == "put" else {}))
    assert res.status_code == 403
    verify.assert_not_awaited()


async def test_another_user_cannot_read_or_delete(http, db, caller, admin_user, regular_user, verify):
    assert (await http.put(URL, json=BODY)).status_code == 200
    caller["user"] = admin_user
    assert (await http.get(f"{URL}?user_id={regular_user.id}")).json()["has_key"] is False
    assert (await http.delete(f"{URL}?user_id={regular_user.id}")).status_code == 200
    assert (await http.delete(f"{URL}/{regular_user.id}")).status_code == 404
    assert (await db.execute(select(MkaUserAiKey.user_id))).scalars().all() == [regular_user.id]


async def test_impersonated_session_cannot_write(http, verify, monkeypatch):
    monkeypatch.setattr(r, "is_impersonating", lambda: True)
    assert (await http.put(URL, json=BODY)).status_code == 403
    assert (await http.delete(URL)).status_code == 403


async def test_office_account_is_flagged(http, db, regular_user, verify, monkeypatch):
    monkeypatch.setattr(r, "is_office_account", AsyncMock(return_value=True))
    assert (await http.get(URL)).json()["is_office_account"] is True


async def test_deleting_the_user_deletes_the_key(http, db, regular_user, verify):
    await http.put(URL, json=BODY)
    fk = next(iter(MkaUserAiKey.__table__.c.user_id.foreign_keys))
    assert fk.column.table is User.__table__ and fk.ondelete == "CASCADE"
