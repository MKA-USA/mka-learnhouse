"""MKA fork: bring your own AI key (design: owner decisions 2026-12-31 / 2027-01-01).

``install()`` plugs into the upstream model-routing and usage hooks when ``MKA_BYOK_ENABLED`` is on. Off, nothing is
installed and AI behaves exactly as upstream.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def is_enabled() -> bool:
    return os.environ.get("MKA_BYOK_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def install() -> bool:
    """Install the model builder and the zero-cost usage hook. Idempotent. Returns whether BYOK is on."""
    if not is_enabled():
        return False
    from src.services.ai import metering
    from src.services.ai.llm import routing
    from src.services.mka.byok import token_request
    from src.services.mka.byok.model import build_routed, zero_cost_hook

    token_request.install()

    routing.set_model_builder(build_routed)
    metering.set_usage_hook(zero_cost_hook(metering.get_usage_hook()))
    logger.info("MKA BYOK enabled: AI calls use the caller's own provider key")
    return True
