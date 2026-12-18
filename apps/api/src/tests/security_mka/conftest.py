"""Adversarial security suite for the MKA member roster API (``/api/v1/mka/members`` + the self-claim hook).

Everything here is synthetic (``@example.invalid`` mailboxes, invented names, TEST-NET IPs). The suite is written to
attack the roster: cross-unit and cross-tenant IDOR, maintainer exclusion, identity-tier leakage on every GET
endpoint, API-token row suppression, the self-claim oracle and its rate limits, claim-link replay / forgery /
epoch invalidation, and the contested-provisional vs auto-confirm race.

Two rules shape the file:

* **Production code is the only thing under test.** Scopes are built with REAL identity-attribute rows so
  ``compliance_scope.resolve_scope`` runs for real (no ``patch`` of the resolver), and rate limits run against a
  real ``fakeredis`` behind the real ``check_rate_limit``. Patching the thing that decides would turn these into
  copy-tests that stay green when the gate is deleted.
* **A finding is never patched over.** Where the roster behaves against a stated invariant the test asserts the
  invariant and carries ``@pytest.mark.xfail(strict=True, reason="SECURITY: ...")``; see ``README.md``.
"""

from datetime import datetime, timedelta
from typing import Optional

import fakeredis
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.api_tokens import APIToken
from src.db.mka_member import MkaMember, MkaMemberAudit, MkaMemberClaim, MkaMemberClaimToken, MkaMemberCourse, utcnow
from src.db.mka_user_profile import MkaUserProfile
from src.db.organization_config import OrganizationConfig
from src.db.roles import Permission, Role, RoleTypeEnum
from src.db.user_organizations import UserOrganization
from src.db.users import PublicUser, User
from src.security.api_token_utils import require_authenticated_user_or_api_token
from src.security.auth import get_authenticated_user, get_current_user
from src.services.api_tokens.api_tokens import generate_api_token
from src.tests.routers.mka_compliance_world import add_attributes, add_course

MEMBERS_BASE = "/api/v1/mka/members"
PROFILE_BASE = "/api/v1/mka/profile"

MAINTAINER_ROLE_ID = 2
MEMBER_ROLE_ID = 4

# Globally routable stand-in client addresses. The RFC 5737 documentation ranges (192.0.2.0/24, 198.51.100.0/24,
# 203.0.113.0/24) are classified ``is_private`` by Python's ``ipaddress``, so ``mka_client_ip`` treats them as our
# own proxy hop and answers "unknown" — the per-IP bucket would then never be exercised. These are the same
# routable stand-ins the shipped MKA claim tests use; ``PUBLIC_IP_HEADERS`` reaches the same bucket through the
# X-Forwarded-For walk an ASGI test client (loopback peer) actually takes.
PUBLIC_IP = "8.8.8.8"
OTHER_PUBLIC_IP = "8.8.4.4"
PUBLIC_IP_HEADERS = {"X-Forwarded-For": PUBLIC_IP}

# Distinctive on purpose: a leak assertion ("this value must not appear in the response") is only meaningful when
# the value cannot occur by accident.
SF_CONTACT_PREFIX = "003SEC00000000"
TOKEN_RIGHTS = ("courses", "activities", "assignments", "coursechapters", "usergroups", "certifications")


# ---------------------------------------------------------------------------
# app / clients
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _admin_role_holds_assignments(request, monkeypatch):
    """Upstream caps an API token's rights by its creator's CURRENT role, and the shared ``ADMIN_RIGHTS`` test
    constant leaves ``assignments`` at its all-False default, so a token minted by the fixture admin would lose
    ``assignments.action_read`` — one of the two rights ``TOKEN_READ`` requires. Real Admin roles hold it
    (``services/setup/setup.py``). Same override ``src/tests/routers/conftest.py`` applies for ``test_mka_*``.

    The module has to be found through the plugin manager: pytest imports the shared conftest under its own name,
    so ``import src.tests.conftest`` would patch a second, unused copy of it."""
    shared = next(
        p for p in request.config.pluginmanager.get_plugins()
        if str(getattr(p, "__file__", "")).endswith("src/tests/conftest.py")
    )
    full = Permission(action_create=True, action_read=True, action_update=True, action_delete=True)
    monkeypatch.setattr(shared, "ADMIN_RIGHTS", shared.ADMIN_RIGHTS.model_copy(update={"assignments": full}))


def build_app(db: AsyncSession) -> FastAPI:
    from src.router import v1_router

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_db_session] = lambda: db
    return app


def session_client(db: AsyncSession, uid: int) -> AsyncClient:
    """A signed-in session for ``uid`` (the auth dependency is overridden; every authorisation gate behind it is
    real)."""
    app = build_app(db)
    user = PublicUser(id=uid, username=f"u{uid}", first_name="F", last_name="L", email=f"u{uid}@x.invalid",
                      user_uuid=f"user_{uid}")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[require_authenticated_user_or_api_token] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


async def token_client(db: AsyncSession, org_id: int, *, update: bool = False, name: str = "sec") -> AsyncClient:
    """An org API token on the REAL auth path (no dependency overrides): Read-only by default, Full Access when
    ``update``."""
    full = await mint_token_row(db, org_id, update=update, name=name)
    return AsyncClient(transport=ASGITransport(app=build_app(db)), base_url="http://t",
                       headers={"Authorization": f"Bearer {full}"})


async def mint_token_row(db: AsyncSession, org_id: int, *, update: bool = False, name: str = "sec",
                         token_id: Optional[int] = None) -> str:
    """Insert an ``APIToken`` row and return its secret. ``token_id`` pins the row's primary key: an
    ``APITokenUser`` carries THAT id in ``.id`` (never a user id), which is exactly the confusion the redeem
    endpoint has to survive."""
    full, prefix, hashed = generate_api_token()
    db.add(APIToken(**({"id": token_id} if token_id is not None else {}),
                    name=name, token_uuid=f"apitoken_{name}_{token_id or int(update)}",
                    token_prefix=prefix, token_hash=hashed, org_id=org_id, created_by_user_id=1,
                    rights={r: {"action_read": True, "action_update": update} for r in TOKEN_RIGHTS},
                    creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    return full


async def token_client_with_id(db: AsyncSession, org_id: int, token_id: int, *,
                               update: bool = True) -> AsyncClient:
    """An org API token whose ROW ID is ``token_id`` — i.e. one that collides with the account ``User.id ==
    token_id``."""
    full = await mint_token_row(db, org_id, update=update, name=f"collide{token_id}", token_id=token_id)
    return AsyncClient(transport=ASGITransport(app=build_app(db)), base_url="http://t",
                       headers={"Authorization": f"Bearer {full}"})


async def members(db, uid, method, path, **kw):
    """One call to ``/mka/members...`` as ``uid``."""
    async with session_client(db, uid) as c:
        return await getattr(c, method)(f"{MEMBERS_BASE}{path}", **kw)


async def put_profile(db, uid, amc_id: Optional[str], *, headers=None, majlis="Dallas"):
    """The self-claim hook: ``PUT /mka/profile/me`` with an AMC ID."""
    body = {"majlis": majlis, "amc_id": amc_id}
    async with session_client(db, uid) as c:
        return await c.put(f"{PROFILE_BASE}/me", json=body, headers=headers or {})


# ---------------------------------------------------------------------------
# world
# ---------------------------------------------------------------------------

async def mk_user(db, org_id: int, uid: int, last: str = "Probesmith", *, first: str = "U",
                  role_id: int = MEMBER_ROLE_ID, email: Optional[str] = None,
                  verified: bool = True) -> User:
    """An account in ``org_id``. ``last`` defaults to a surname no roster row carries, so a queue row that leaks a
    claimant's full name is distinguishable from one that leaks a roster surname."""
    mailbox = email or f"user{uid}.probe@example.invalid"
    db.add(User(id=uid, username=f"sec{uid}", first_name=first, last_name=last, email=mailbox, password="x",
                user_uuid=f"user_sec{uid}", email_verified=verified, email_verified_at=str(datetime.now()),
                signup_method="google", creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()
    if org_id is not None:
        db.add(UserOrganization(user_id=uid, org_id=org_id, role_id=role_id,
                                creation_date=str(datetime.now()), update_date=str(datetime.now())))
        await db.commit()
    return await db.get(User, uid)


async def officeholder(db, org_id: int, uid: int, local: str, *, last: str = "Qaidprobe",
                       role_id: int = MEMBER_ROLE_ID, **effective) -> User:
    """A user whose scope comes from a REAL identity-attribute row, so ``resolve_scope`` derives it exactly as it
    does in production (``level``/``role``/``majlis``/``region``/``department``)."""
    mailbox = f"{local}@example.invalid"
    user = await mk_user(db, org_id, uid, last, role_id=role_id, email=mailbox)
    await add_attributes(db, uid, mailbox, **effective)
    return user


async def mk_member(db, org_id: int, n: int, *, majlis: str = "Dallas", region: str = "Gulf",
                    first: Optional[str] = None, last: Optional[str] = None, amc: Optional[str] = None,
                    email: Optional[str] = None, active: bool = True, user_id: Optional[int] = None,
                    link_status: Optional[str] = None, provisional_days: Optional[int] = None,
                    sf_contact: Optional[str] = None) -> MkaMember:
    """A roster row. Names/AMC/mailbox default to values derived from ``n`` so a leak assertion can name the exact
    row it is about."""
    surname = last or f"Surname{n:02d}xq"
    m = MkaMember(
        org_id=org_id, sf_contact_id=sf_contact or f"{SF_CONTACT_PREFIX}{n:02d}",
        amc_id=amc if amc is not None else f"900{n:04d}",
        first_name=first or f"First{n:02d}", last_name=surname,
        sf_email=email if email is not None else f"roster{n:02d}.secret@example.invalid",
        majlis=majlis, region=region, tanzeem="khuddam", sf_status="Active", active=active,
        user_id=user_id, link_status=link_status,
        owner_notice="sent" if link_status == "provisional" else None,  # M2: only a notified owner lets the clock confirm
        provisional_until=utcnow() + timedelta(days=provisional_days) if provisional_days is not None else None,
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def pending_claim(db, member: MkaMember, user_id: int, *, reason: str = "last_name_mismatch",
                        source: str = "signup_amc", age_days: int = 0, status: str = "pending") -> MkaMemberClaim:
    """A claim row written directly (the queue's own decisions are what the tests exercise, not the writer)."""
    db.add(MkaMemberClaim(org_id=member.org_id, member_id=member.id, user_id=user_id, source=source,
                          status=status, reason=reason,
                          created_at=utcnow() - timedelta(days=age_days)))
    await db.commit()
    return (await db.execute(select(MkaMemberClaim).where(
        MkaMemberClaim.member_id == member.id, MkaMemberClaim.user_id == user_id))).scalars().one()


async def member_wide_course(db, org_id: int, cid: int, uuid: str, name: str, department: Optional[str],
                             n_lessons: int = 2) -> None:
    await add_course(db, org_id, cid, uuid, name, n_lessons, base=cid * 100)
    db.add(MkaMemberCourse(org_id=org_id, course_id=cid, department=department))
    await db.commit()


async def audits(db, action: Optional[str] = None) -> list[MkaMemberAudit]:
    stmt = select(MkaMemberAudit)
    if action is not None:
        stmt = stmt.where(MkaMemberAudit.action == action)
    return list((await db.execute(stmt.order_by(MkaMemberAudit.id))).scalars().all())


async def claim_rows(db) -> list[MkaMemberClaim]:
    return list((await db.execute(select(MkaMemberClaim).order_by(MkaMemberClaim.id))).scalars().all())


async def token_rows(db) -> list[MkaMemberClaimToken]:
    return list((await db.execute(select(MkaMemberClaimToken))).scalars().all())


async def reload(db, obj):
    """The row as the database holds it now (never the session's cached copy)."""
    return (await db.execute(
        select(type(obj)).where(type(obj).id == obj.id).execution_options(populate_existing=True)
    )).scalars().one()


async def state_snapshot(db) -> dict:
    """Every roster-side fact a refusal must leave alone: link state, claim state, minted tokens and the audit
    trail. A 403 that still wrote something is not a 403."""
    member_rows = (await db.execute(
        select(MkaMember.id, MkaMember.user_id, MkaMember.link_status, MkaMember.claim_epoch,
               MkaMember.claim_method, MkaMember.provisional_until).order_by(MkaMember.id)
    )).all()
    claim_state = (await db.execute(
        select(MkaMemberClaim.id, MkaMemberClaim.status, MkaMemberClaim.decided_by, MkaMemberClaim.reason)
        .order_by(MkaMemberClaim.id)
    )).all()
    tokens = (await db.execute(
        select(MkaMemberClaimToken.jti, MkaMemberClaimToken.used_at, MkaMemberClaimToken.used_by)
    )).all()
    trail = (await db.execute(
        select(MkaMemberAudit.action, MkaMemberAudit.actor_user_id, MkaMemberAudit.member_id,
               MkaMemberAudit.user_id).order_by(MkaMemberAudit.id)
    )).all()
    profiles = (await db.execute(
        select(MkaUserProfile.user_id, MkaUserProfile.amc_id).order_by(MkaUserProfile.user_id)
    )).all()
    return {
        "members": [tuple(r) for r in member_rows],
        "claims": [tuple(r) for r in claim_state],
        "tokens": [tuple(r) for r in tokens],
        "audit": [tuple(r) for r in trail],
        "profiles": [tuple(r) for r in profiles],
    }


async def profile_of(db, uid: int) -> Optional[MkaUserProfile]:
    return (await db.execute(select(MkaUserProfile).where(MkaUserProfile.user_id == uid))).scalars().first()


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _no_background_ownership_email():
    """Every provisional link schedules the ownership email as a fire-and-forget task with its own session on the same
    bind. Under the test engine's single shared connection (SQLite StaticPool) that task fails (mail is unconfigured)
    and its rollback can wipe a later request's rows mid-test, which made replay tests flaky. These suites are about
    claim outcomes, not mail, so the task is never scheduled. A test that cares patches it again itself."""
    with patch("src.services.mka.member_claim._schedule_ownership_email"):
        yield


@pytest.fixture(autouse=True)
def claim_secret(monkeypatch):
    monkeypatch.setenv("MKA_MEMBER_CLAIM_SECRET", "sec-suite-secret-not-real")


@pytest.fixture(autouse=True)
def fake_redis():
    """The REAL ``check_rate_limit`` over a fake Redis, so limit values and fail-closed behaviour are the shipped
    ones (patching ``check_rate_limit`` itself would only test the patch).

    Autouse on purpose: without a limiter every MKA claim gate fails CLOSED, so a test that forgot to ask for one
    would silently never link anything and still look green."""
    r = fakeredis.FakeRedis()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.services.security.rate_limiting.get_redis_connection", lambda: r)
        yield r


@pytest.fixture
def broken_redis(fake_redis):
    """A limiter that errors: every MKA gate must fail CLOSED (no lookup, no link, no redeem). Requests
    ``fake_redis`` so it is guaranteed to be applied on top of it."""

    def boom():
        raise RuntimeError("redis unavailable")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.services.security.rate_limiting.get_redis_connection", boom)
        yield


class SimpleWorld:
    """Namespace for the seeded world (attribute access keeps the tests readable)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def actor(self, name: str) -> User:
        return self.actors[name]

    def uid(self, name: str) -> int:
        return int(self.actors[name].id)

    def row(self, name: str) -> MkaMember:
        return self.roster[name]

    def mid(self, name: str) -> int:
        return int(self.roster[name].id)


@pytest.fixture
async def world(db, org, other_org, admin_user, regular_user):
    """Org 1 (``test-org``): Dallas/Gulf, Austin/Gulf and Boston/Northeast roster rows, a maintainer, and one real
    officeholder per scope tier. Org 2 (``other-org``): its own Dallas row, to attack cross-tenant.

    Ids are fixed so a test can name the actor it means. 1 = admin, 2 = plain member (conftest fixtures)."""
    for o in (org, other_org):  # the token path reads the org plan from its config
        db.add(OrganizationConfig(org_id=o.id, config={"config_version": "2.0"},
                                  creation_date=str(datetime.now()), update_date=str(datetime.now())))
    db.add(Role(id=MAINTAINER_ROLE_ID, name="Maintainer", org_id=org.id, role_type=RoleTypeEnum.TYPE_ORGANIZATION,
                role_uuid="role_sec_maint", rights={},
                creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()

    # --- actors (org 1) -------------------------------------------------------------------------
    actors = {
        "maintainer": await mk_user(db, org.id, 10, "Maintprobe", role_id=MAINTAINER_ROLE_ID),
        "qaid_dallas": await officeholder(db, org.id, 11, "qaid.dallas",
                                          level="local", role="qaid", majlis="Dallas", region="Gulf"),
        "qaid_austin": await officeholder(db, org.id, 12, "qaid.austin",
                                          level="local", role="qaid", majlis="Austin", region="Gulf"),
        "qaid_boston": await officeholder(db, org.id, 13, "qaid.boston",
                                          level="local", role="qaid", majlis="Boston", region="Northeast"),
        "rq_gulf": await officeholder(db, org.id, 14, "rq.gulf",
                                      level="regional", role="regional_qaid", region="Gulf"),
        "rq_northeast": await officeholder(db, org.id, 15, "rq.northeast",
                                           level="regional", role="regional_qaid", region="Northeast"),
        "mohtamim_tabligh": await officeholder(db, org.id, 16, "mohtamim.tabligh",
                                               level="national", role="mohtamim", department="tabligh"),
        "national_sadr": await officeholder(db, org.id, 17, "sadr.national",
                                            level="national", role="sadr"),
        # a maintainer who ALSO holds a Majlis Qaid attribute: the role gate must still win
        "maintainer_qaid": await officeholder(db, org.id, 18, "maint.qaid", role_id=MAINTAINER_ROLE_ID,
                                              level="local", role="qaid", majlis="Dallas", region="Gulf"),
    }
    # --- actors (org 2) -------------------------------------------------------------------------
    actors["org2_admin"] = await mk_user(db, other_org.id, 20, "Orgtwoadmin", role_id=1)
    actors["org2_qaid_dallas"] = await officeholder(db, other_org.id, 21, "org2.qaid.dallas",
                                                    level="local", role="qaid", majlis="Dallas", region="Gulf")

    # --- roster --------------------------------------------------------------------------------
    roster = {
        "dallas": await mk_member(db, org.id, 1, majlis="Dallas", region="Gulf",
                                  first="Aydin", last="Zebraquill", amc="9001001"),
        "austin": await mk_member(db, org.id, 2, majlis="Austin", region="Gulf",
                                  first="Baran", last="Yarrowmint", amc="9001002"),
        "boston": await mk_member(db, org.id, 3, majlis="Boston", region="Northeast",
                                  first="Cemal", last="Windrift", amc="9001003"),
        "dallas_inactive": await mk_member(db, org.id, 4, majlis="Dallas", region="Gulf",
                                           first="Derya", last="Sunmarsh", amc="9001004", active=False),
        "org2_dallas": await mk_member(db, other_org.id, 91, majlis="Dallas", region="Gulf",
                                       first="Eren", last="Crossvault", amc="9002001"),
    }
    # --- member-wide courses: one general, one for the tabligh department -----------------------
    await member_wide_course(db, org.id, 1, "course_sec_general", "Sec General", None)
    await member_wide_course(db, org.id, 2, "course_sec_tabligh", "Sec Tabligh", "tabligh")
    await member_wide_course(db, other_org.id, 3, "course_sec_org2", "Sec Org2", None)

    return SimpleWorld(org=org, other_org=other_org, admin=admin_user, member=regular_user,
                       actors=actors, roster=roster)


def claim_token_of(url: str) -> str:
    """The token out of a minted claim-link URL."""
    return url.split("token=", 1)[1]
