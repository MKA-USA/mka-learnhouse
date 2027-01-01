"""MKA fork: a provider model built with a user's own key, and the one-call check of that key."""

from __future__ import annotations

from http.cookiejar import DefaultCookiePolicy
from typing import Any, Optional

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.settings import ModelSettings

from src.services.ai.llm.provider import shared_provider
from src.services.ai.llm.tiers import model_for_tier

LABELS = {"fireworks": "Fireworks", "openai": "OpenAI", "anthropic": "Anthropic", "openrouter": "OpenRouter"}

# Per-provider model for each of upstream's tiers, used when the user names none.
DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "fireworks": {
        "fast": "accounts/fireworks/models/glm-5p3-flash",
        "standard": "accounts/fireworks/models/glm-5p3-flash",
        "pro": "accounts/fireworks/models/glm-5p3",
    },
    "openai": {"fast": "gpt-6-luna", "standard": "gpt-6.1-terra", "pro": "gpt-6.1-sol"},
    "anthropic": {"fast": "claude-haiku-5-5", "standard": "claude-sonnet-5-5", "pro": "claude-opus-5-5"},
    "openrouter": {
        "fast": "anthropic/claude-haiku-5.5",
        "standard": "anthropic/claude-sonnet-5.5",
        "pro": "anthropic/claude-opus-5.5",
    },
}

# Set explicitly so an OPENAI_BASE_URL / ANTHROPIC_BASE_URL on the server can never receive a user's key.
_BASE_URLS = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}


def tier_of(model_name: str) -> str:
    """The tier upstream asked for, from the model name it passed."""
    for tier in ("standard", "fast", "pro"):  # standard first: a deployment may use one name for several tiers
        if model_name == model_for_tier(tier):  # type: ignore[arg-type]
            return tier
    return "standard"


def model_for(provider: str, requested: str, chosen: Optional[str]) -> str:
    return chosen or DEFAULT_MODELS[provider][tier_of(requested)]


def _new_client(**kwargs: Any) -> Any:
    from pydantic_ai.models import create_async_httpx2_client

    client = create_async_httpx2_client(**kwargs)
    # The pool is shared between users: never store a cookie that the next user's call would replay.
    client.cookies.jar.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    return client


def _http_client() -> Any:
    """One connection pool per event loop (keys are per request headers, not per pool)."""
    return shared_provider(_new_client)


def build_user_model(provider: str, api_key: str, model_name: str) -> Any:
    if provider == "anthropic":
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(
            model_name,
            provider=AnthropicProvider(api_key=api_key, base_url=_BASE_URLS[provider], http_client=_http_client()),
        )

    if provider == "openai":
        # The Responses API: current OpenAI models refuse tools (and so structured output) over Chat Completions.
        from pydantic_ai.models.openai import OpenAIResponsesModel
        from pydantic_ai.providers.openai import OpenAIProvider

        return OpenAIResponsesModel(
            model_name,
            provider=OpenAIProvider(api_key=api_key, base_url=_BASE_URLS[provider], http_client=_http_client()),
        )

    from pydantic_ai.models.openai import OpenAIChatModel

    if provider == "fireworks":
        from pydantic_ai.providers.fireworks import FireworksProvider

        prov: Any = FireworksProvider(api_key=api_key, http_client=_http_client())
    elif provider == "openrouter":
        from pydantic_ai.providers.openrouter import OpenRouterProvider

        prov = OpenRouterProvider(api_key=api_key, http_client=_http_client())
    else:
        raise ValueError("unknown AI provider")
    return OpenAIChatModel(model_name, provider=prov)


async def verify_key(provider: str, api_key: str, model_name: str) -> Optional[str]:
    """One minimal call. None when it works, else a short error code (never the provider's response)."""
    try:
        model = build_user_model(provider, api_key, model_name)
        await model.request(
            [ModelRequest(parts=[UserPromptPart(content="Reply with OK.")])],
            ModelSettings(max_tokens=16, timeout=20),
            ModelRequestParameters(),
        )
    except ModelHTTPError as exc:
        if exc.status_code in (401, 403):
            return "invalid_key"
        if exc.status_code in (400, 404):
            return "invalid_model"
        if exc.status_code in (402, 429):
            return "quota_exceeded"
        return "provider_error"
    except Exception:  # noqa: BLE001 - exception text could echo the request; only the code leaves
        return "provider_error"
    return None
