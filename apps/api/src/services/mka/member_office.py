"""MKA fork: office accounts never hold a roster membership.

An officeholder often has two accounts: a role mailbox (the "office account", handed to the next holder every Nov 1)
and a personal account. Membership and member progress always sit on the PERSONAL account, so an office account must
never be linked to a roster row (owner decision 2026-12-17).

``is_office_account`` is the single test. It reads the stored effective flag (``mka_user_attributes.eff_is_officeholder``,
which already folds in admin overrides and the roster layer). When there is no attributes row, or the flag is NULL, it
falls back to the identity parser on the account's email; ``is_officeholder=True`` there (an ``ambiguous`` status
included) counts as office. Never raises for a missing user: an unknown account is not an office account.
"""

import logging
from typing import Iterable

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

logger = logging.getLogger(__name__)

OFFICE_ACCOUNT_REASON = "office_account"
OFFICE_ACCOUNT_MESSAGE = "This is an office account. Claim your membership from your personal account."
OFFICE_ACCOUNT_CONFLICT = "Office accounts cannot hold a membership; link the member's personal account."


class OfficeAccountError(Exception):
    """Raised by ``link_member`` when the target account is an office account."""


async def office_user_ids(db: AsyncSession, user_ids: Iterable[int]) -> set[int]:
    """Subset of ``user_ids`` that are office accounts (two queries, whatever the number of accounts)."""
    from src.db.mka_user_attributes import MkaUserAttributes  # lazy: keeps this module cycle-free
    from src.db.users import User
    from src.services.mka.attributes import get_rules, normalize_email
    from src.services.mka.identity_parser import parse_identity

    ids = {int(u) for u in user_ids}
    if not ids:
        return set()
    flags = dict(
        (
            await db.execute(
                select(MkaUserAttributes.user_id, MkaUserAttributes.eff_is_officeholder).where(
                    MkaUserAttributes.user_id.in_(ids)  # type: ignore[attr-defined]
                )
            )
        ).all()
    )
    office = {uid for uid, flag in flags.items() if flag is True}
    unknown = {uid for uid in ids if flags.get(uid) is None}  # no row, or a NULL flag: ask the parser
    if unknown:
        rules = get_rules()
        for uid, email in (
            await db.execute(select(User.id, User.email).where(User.id.in_(unknown)))  # type: ignore[attr-defined]
        ).all():
            if email and parse_identity(normalize_email(email), rules).is_officeholder is True:
                office.add(uid)
    return office


async def is_office_account(db: AsyncSession, user_id: int) -> bool:
    return int(user_id) in await office_user_ids(db, [user_id])


async def is_office_mailbox(db: AsyncSession, user_id: int) -> bool:
    """The identity parser's view of the account's EMAIL only (a role mailbox such as ``qaid.<majlis>@...``). Unlike
    :func:`is_office_account` this ignores the stored effective flag, which an admin override can change: used by the
    office-account handover, a destructive action that must not be unlockable (or blockable) by an override."""
    from src.db.users import User
    from src.services.mka.attributes import get_rules, normalize_email
    from src.services.mka.identity_parser import parse_identity

    email = (await db.execute(select(User.email).where(User.id == int(user_id)))).scalars().first()
    return bool(email) and parse_identity(normalize_email(email), get_rules()).is_officeholder is True
