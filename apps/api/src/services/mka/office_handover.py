"""MKA fork: helpers for the office-account handover (security review M6).

``clear_reset_codes`` deletes every outstanding password-reset code of a user. Upstream ``_invalidate_reset_codes`` does
the same scan but swallows Redis errors; the handover has to REPORT a failure (a code the old holder asked for before
the handover would otherwise still reset the new holder's password), so this variant returns False instead.

Not fork-safe, so not done here: making upstream redemption reject a code created before ``password_changed_at``
(``_consume_reset_code`` in ``services/users/password_reset.py`` would compare the stored ``created_at``).
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def clear_reset_codes(user_uuid: str, *, redis_client: Optional[Any] = None) -> bool:
    """Delete ``pwd_reset:user:{user_uuid}:*`` (org-scoped AND platform-scoped codes). True on success, False when
    Redis is missing or fails."""
    try:
        if redis_client is None:
            from src.services.users.password_reset import _get_redis_connection

            redis_client = _get_redis_connection()
        keys = list(redis_client.scan_iter(match=f"pwd_reset:user:{user_uuid}:*", count=100))
        if keys:
            redis_client.delete(*keys)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("MKA office handover: could not clear reset codes", exc_info=True)
        return False
