"""MKA fork: the model every text AI call runs on while BYOK is enabled.

``build_routed`` (the upstream model builder) ALWAYS answers with a ``ByokModel``: returning None or raising would
silently fall back to MKA's server key. Which key a call uses is decided at request time from the active credit
meter's user and org only, never from request input:

* authenticated by an API token: refused, the meter's user is not a signed-in person;
* the user stored a key: their provider and model, and the call costs the org nothing;
* no key, but an admin of the meter's org or backoffice staff: the configured server model;
* anything else (no meter, no user, impersonation, unreadable key): refused.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any, Optional
from uuid import uuid4

from fastapi import HTTPException
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import Model
from sqlmodel import select

from src.db.user_organizations import UserOrganization
from src.security.backoffice import is_backoffice_staff_account
from src.security.impersonation import is_impersonating
from src.security.rbac.constants import ADMIN_ROLE_IDS
from src.services.ai import metering
from src.services.ai.llm.provider import AINotConfiguredError, build_native_model
from src.services.ai.llm.routing import RoutedModel
from src.services.mka.byok import crypto, providers, store
from src.services.mka.byok.token_request import is_token_request

logger = logging.getLogger(__name__)

_META = "mka_byok_models"  # per meter: {ByokModel instance key: Resolved}
BYOK_FLAG = "mka_byok_user_key"
TOKEN_MESSAGE = "AI features need a signed-in user; API tokens can't use AI keys"


class ByokError(HTTPException, AINotConfiguredError):
    """403 with a user-facing message. Also an ``AINotConfiguredError`` so the AI routers that answer that with
    ``HTTPException(403, str(e))`` pass the message through."""

    def __init__(self, detail: str):
        super().__init__(status_code=403, detail=detail)

    def __str__(self) -> str:
        return str(self.detail)


def add_key_message() -> str:
    from src.services.email.utils import _configured_frontend_base_url

    return f"Add your own AI key to use AI features: {_configured_frontend_base_url() or ''}/account/ai-key"


def _session_factory() -> Any:
    from src.core.events import database

    return database._async_session_factory


@dataclass
class Resolved:
    model: Any
    user_id: int
    provider: Optional[str] = None  # None: the server's model
    secret: Optional[str] = field(default=None, repr=False)
    ciphertext: Optional[str] = field(default=None, repr=False)


async def _resolve(model_name: str, meter: Any) -> Resolved:
    if is_token_request():
        raise ByokError(TOKEN_MESSAGE)
    if meter is None or meter.user_id is None or is_impersonating():
        raise ByokError(add_key_message())
    user_id = int(meter.user_id)
    async with _session_factory()() as db:
        row = await store.get_key(db, user_id)
        if row is None:
            roles = (
                await db.execute(
                    select(UserOrganization.role_id).where(
                        UserOrganization.user_id == user_id, UserOrganization.org_id == meter.org_id
                    )
                )
            ).scalars().all()
            # The account's own flag: outside the platform console upstream treats a staff session as an ordinary
            # user's for org access, but the owner decided staff keep MKA's key.
            if any(r in ADMIN_ROLE_IDS for r in roles) or await is_backoffice_staff_account(user_id, db):
                return Resolved(build_native_model(model_name), user_id)
            raise ByokError(add_key_message())
        provider, ciphertext, chosen, last_error = row.provider, row.key_ciphertext, row.model, row.last_error
    if last_error == "invalid_key":
        raise ByokError(f"Your saved {providers.LABELS[provider]} key was rejected; update it")
    try:
        secret = crypto.decrypt(ciphertext)
        inner = providers.build_user_model(provider, secret, providers.model_for(provider, model_name, chosen))
    except Exception as exc:  # noqa: BLE001 - fail closed; type only, never the message
        logger.warning("MKA BYOK: stored key of user %s unusable (%s)", user_id, type(exc).__name__)
        inner = None
    if inner is None:
        raise ByokError(add_key_message())
    return Resolved(inner, user_id, provider, secret, ciphertext)


class ByokModel(Model):
    """Delegates to a model chosen per credit meter. The choice is cached on the meter, never on this instance, so
    one instance shared between requests can't carry one user's key into another's call."""

    def __init__(self, model_name: str):
        super().__init__()
        self._requested = model_name
        self._cache_key = uuid4().hex  # not id(self): ids are reused after garbage collection

    def _peek(self) -> Optional[Resolved]:
        meter = metering.current_meter()
        return None if meter is None else meter.meta.get(_META, {}).get(self._cache_key)

    async def _ensure(self) -> Resolved:
        meter = metering.current_meter()
        resolved = self._peek()
        if resolved is None:
            resolved = await _resolve(self._requested, meter)
            if resolved.provider is not None:
                # The user pays the provider: no credit floor, and the usage hook records cost 0.
                meter.minimum = 0
                meter.meta[BYOK_FLAG] = True
            meter.meta.setdefault(_META, {})[self._cache_key] = resolved
        return resolved

    # ── identity (used by pydantic-ai around a request) ─────────────────────

    @property
    def model_name(self) -> str:
        r = self._peek()
        return r.model.model_name if r else self._requested

    @property
    def system(self) -> str:
        r = self._peek()
        return r.model.system if r else "byok"

    @property
    def base_url(self) -> Optional[str]:
        r = self._peek()
        return r.model.base_url if r else None

    @property
    def profile(self):  # type: ignore[override]
        r = self._peek()
        return r.model.profile if r else super().profile

    @property
    def settings(self):
        r = self._peek()
        return r.model.settings if r else None

    def prepare_request(self, model_settings, model_request_parameters):
        r = self._peek()
        if r:
            return r.model.prepare_request(model_settings, model_request_parameters)
        return super().prepare_request(model_settings, model_request_parameters)

    def prepare_messages(self, messages, model_request_parameters=None):
        r = self._peek()
        if r:
            return r.model.prepare_messages(messages, model_request_parameters)
        return super().prepare_messages(messages, model_request_parameters)

    def customize_request_parameters(self, model_request_parameters):
        r = self._peek()
        if r:
            return r.model.customize_request_parameters(model_request_parameters)
        return super().customize_request_parameters(model_request_parameters)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None

    @contextlib.asynccontextmanager
    async def _run_scope(self):
        # An agent run enters this before its first step, so the provider's profile and output mode are known.
        r = await self._ensure()
        async with r.model._run_scope():
            yield

    # ── requests ────────────────────────────────────────────────────────────

    @staticmethod
    def _settings_for(r: Resolved, model_settings):
        # Anthropic rejects sampling parameters; the caller couldn't know the provider when it built the settings.
        if r.provider == "anthropic" and model_settings:
            return {k: v for k, v in model_settings.items() if k not in ("temperature", "top_p", "top_k")}
        return model_settings

    async def _failure(self, r: Resolved, exc: ModelHTTPError) -> Optional[Exception]:
        """The exception to raise instead of ``exc``, or None to let it through."""
        if r.provider is None:
            return None
        if exc.status_code == 401:
            try:
                async with _session_factory()() as db:
                    await store.set_error(db, r.user_id, r.ciphertext or "", "invalid_key")
            except Exception as err:  # noqa: BLE001
                logger.warning("MKA BYOK: could not record invalid key (%s)", type(err).__name__)
            return ByokError(f"Your AI key was rejected by {providers.LABELS[r.provider]}")
        reason = {402: "out of credit", 403: "not allowed", 429: "rate limited"}.get(exc.status_code)
        if reason is not None:
            if "insufficient_quota" in str(exc):
                reason = "out of credit"
            # Our own words: upstream's quota message speaks of the platform's quota, not the user's key.
            return ByokError(f"Your {providers.LABELS[r.provider]} key was refused: {reason}")
        if r.secret and r.secret in str(exc):
            return ModelHTTPError(exc.status_code, exc.model_name, "<redacted>")
        return None

    async def request(self, messages, model_settings, model_request_parameters):
        r = await self._ensure()
        try:
            return await r.model.request(messages, self._settings_for(r, model_settings), model_request_parameters)
        except ModelHTTPError as exc:
            replacement = await self._failure(r, exc)
            if replacement is None:
                raise
        # Raised outside the except block: no provider response body in the traceback chain.
        raise replacement

    @contextlib.asynccontextmanager
    async def request_stream(self, messages, model_settings, model_request_parameters, run_context=None):
        r = await self._ensure()
        try:
            async with r.model.request_stream(
                messages, self._settings_for(r, model_settings), model_request_parameters, run_context
            ) as stream:
                yield stream
            return
        except ModelHTTPError as exc:
            replacement = await self._failure(r, exc)
            if replacement is None:
                raise
        raise replacement


def build_routed(model_name: str, feature: Optional[str]) -> RoutedModel:
    """The upstream model builder. Must not return None or raise (both mean "use the server key")."""
    return RoutedModel(model=ByokModel(model_name), price_name=model_name)


def zero_cost_hook(previous: Optional[metering.UsageHook]) -> metering.UsageHook:
    """Usage hook: calls billed to a user's own key cost the org nothing. Chains any hook already installed."""
    if previous is not None and getattr(previous, "_mka_byok", False):
        return previous

    def hook(usage, provider_name, details) -> None:
        if previous is not None:
            previous(usage, provider_name, details)
        meter = metering.current_meter()
        if meter is not None and meter.meta.get(BYOK_FLAG):
            usage.cost_usd_override = 0.0

    hook._mka_byok = True  # type: ignore[attr-defined]
    return hook
