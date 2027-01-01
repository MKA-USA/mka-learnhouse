"""MKA fork: is the current request authenticated by an API token? BYOK refuses AI for those.

A token principal's ``id`` is the token row's id, and several AI routers use it (or the token creator's id) as the
meter's user, so the meter can't say whose key to use. The mark is set from the same ``Authorization`` prefix the auth
resolver branches on, per request, by wrapping upstream's outermost-of-the-route AI middleware (no upstream edit). The
two principal builders are wrapped as well, for any path that authenticates a token some other way.
"""

from __future__ import annotations

import functools
from contextvars import ContextVar

from starlette.datastructures import Headers

_token_request: ContextVar[bool] = ContextVar("mka_byok_token_request", default=False)


def is_token_request() -> bool:
    return _token_request.get()


def _has_api_token(scope) -> bool:
    # Same test as ``security.auth``: both ``lh_`` and ``lh_sa_`` (backoffice) tokens.
    return Headers(scope=scope).get("authorization", "").strip().lower().startswith("bearer lh_")


def install() -> None:
    """Idempotent. A renamed upstream name raises here, so BYOK never starts without the mark."""
    from src.core.middleware.ai_credits import AICreditsHeaderMiddleware
    from src.security import auth

    call = AICreditsHeaderMiddleware.__call__
    if not getattr(call, "_mka_byok", False):

        @functools.wraps(call)
        async def marked_call(self, scope, receive, send):
            if scope.get("type") != "http":
                return await call(self, scope, receive, send)
            # Set on EVERY request and reset after: a server that reuses a context can't carry a mark over.
            token = _token_request.set(_has_api_token(scope))
            try:
                await call(self, scope, receive, send)
            finally:
                _token_request.reset(token)

        marked_call._mka_byok = True  # type: ignore[attr-defined]
        AICreditsHeaderMiddleware.__call__ = marked_call  # type: ignore[method-assign]

    build = auth.api_token_user_from
    if not getattr(build, "_mka_byok", False):

        @functools.wraps(build)
        def marked_build(api_token):
            _token_request.set(True)
            return build(api_token)

        marked_build._mka_byok = True  # type: ignore[attr-defined]
        auth.api_token_user_from = marked_build

    validate = auth.validate_backoffice_api_token
    if not getattr(validate, "_mka_byok", False):

        @functools.wraps(validate)
        async def marked_validate(token, db_session):
            user = await validate(token, db_session)
            if user is not None:
                _token_request.set(True)
            return user

        marked_validate._mka_byok = True  # type: ignore[attr-defined]
        auth.validate_backoffice_api_token = marked_validate
