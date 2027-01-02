"""MKA fork: course campaign endpoints (mounted at /mka/campaigns). Spec 2026-12-31-mka-course-campaigns-design.md.

Every route takes ``?org_id=`` and decides with ``campaign_access.resolve_access`` (API tokens are refused), except:

* ``GET /access`` answers any signed-in person, so the menu can use it.
* ``GET /course-image/{course_uuid}.jpg`` needs no sign-in: mail clients fetch it.

``cron_router`` is the scheduler's daily run; ``routers/mka_automation.py`` mounts it at /mka/automation/campaigns/run,
where ``X-MKA-Cron-Secret`` is the only gate.

Drafting, approving and reading work while the campaigns switch is off; only sending depends on it.
"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.events.database import get_db_session
from src.db.users import APITokenUser, BackofficeAPITokenUser
from src.security.auth import get_authenticated_user
from src.services.mka import automation_config as cfg
from src.services.mka import campaign_access, campaign_run, campaigns as svc, campaigns_image
from src.services.mka import campaign_people as cp
from src.services.mka.automation_auth import require_cron_secret
from src.services.mka.campaign_access import Access

router = APIRouter()
cron_router = APIRouter()

NO_STORE = "private, no-store"
MAX_DB_INT = 2_147_483_647


def _storable(value: str) -> str:
    """Text the database can hold: a NUL is a 500 from the driver."""
    if "\x00" in value:
        raise ValueError("contains a NUL character")
    return value


def _leader(value: str) -> str:
    address = _storable(value).strip().lower()
    if not (cfg.valid_address(address) and address.endswith(cp.RECIPIENT_DOMAIN)):
        raise ValueError(f"only {cp.RECIPIENT_DOMAIN} addresses")
    return address


Text = Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(_storable)]
CourseId = Annotated[int, Field(ge=1, le=MAX_DB_INT)]
Values = Annotated[list[Annotated[str, Field(max_length=100), AfterValidator(_storable)]], Field(max_length=100)]


class PeopleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    departments: Values = Field(default_factory=list)
    levels: Values = Field(default_factory=list)
    roles: Values = Field(default_factory=list)


class ContentIn(BaseModel):
    """An unknown key is refused: a misspelled ``people`` would otherwise widen the recipients."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[Text, Field(max_length=120)] = ""
    subject: Annotated[Text, Field(max_length=150)] = ""
    intro: Annotated[Text, Field(max_length=1000)] = ""
    course_ids: list[CourseId] = Field(min_length=1, max_length=8)
    people: PeopleIn = Field(default_factory=PeopleIn)
    schedule: Literal["ramp", "weekly", "once"] = "ramp"
    escalation_emails: list[Annotated[str, Field(max_length=254), AfterValidator(_leader)]] = Field(
        default_factory=list, max_length=10
    )
    escalation_dates: list[date] = Field(default_factory=list, max_length=10)
    # Ignored for a department head (the server sets theirs). An admin narrows with people.departments instead.
    department: Annotated[str, Field(max_length=100), AfterValidator(_storable)] | None = None


class CampaignIn(ContentIn):
    name: Annotated[Text, Field(min_length=1, max_length=120)]
    subject: Annotated[Text, Field(min_length=1, max_length=150)]


class CampaignPut(CampaignIn):
    version: int = Field(ge=1, le=MAX_DB_INT)


class PreviewIn(ContentIn):
    campaign_uuid: str | None = Field(default=None, max_length=100)  # previewing a saved campaign: use its department


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, le=MAX_DB_INT)


class ConfirmIn(VersionIn):
    """Both numbers as the admin saw them: everyone in the campaign, and how many of them will be emailed."""

    expected_count: int = Field(ge=0, le=MAX_DB_INT)
    expected_to_email: int = Field(ge=0, le=MAX_DB_INT)


class ReturnIn(VersionIn):
    note: Annotated[Text, Field(max_length=1000)] = ""


OrgId = Query(..., ge=1, le=MAX_DB_INT)
CampaignUuid = Path(..., max_length=100)


async def _access(
    request: Request, response: Response, org_id: int = OrgId,
    current_user=Depends(get_authenticated_user), db_session: AsyncSession = Depends(get_db_session),
) -> Access:
    response.headers["Cache-Control"] = NO_STORE
    return await campaign_access.resolve_access(request, current_user, org_id, db_session)


def _admin(access: Access = Depends(_access)) -> Access:
    if not access.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return access


def _drafter(access: Access = Depends(_access)) -> Access:
    if not access.can_draft:
        raise HTTPException(status_code=403, detail="Only admins and department heads can prepare a campaign")
    return access


def _head(access: Access = Depends(_access)) -> Access:
    if access.head_department is None:
        raise HTTPException(status_code=403, detail="Only a department head submits a campaign for approval")
    return access


def _fields(body: ContentIn, access: Access) -> dict:
    if access.is_admin and body.department is not None:
        raise HTTPException(status_code=422, detail="Choose departments in people.departments")
    data = body.model_dump(exclude={"department", "version", "campaign_uuid"})
    data["people"] = body.people.model_dump()
    data["escalation_dates"] = body.escalation_dates  # dates, not strings
    return data


@router.get("/access")
async def api_access(
    request: Request, response: Response, org_id: int = OrgId,
    current_user=Depends(get_authenticated_user), db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    response.headers["Cache-Control"] = NO_STORE
    if isinstance(current_user, (APITokenUser, BackofficeAPITokenUser)):
        raise HTTPException(status_code=403, detail="Campaign access required")
    try:
        access = await campaign_access.resolve_access(request, current_user, org_id, db_session)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return {"can_view": False, "is_admin": False, "view_all": False, "department": None}
    return {"can_view": True, "is_admin": access.is_admin, "view_all": access.view_all,
            "department": access.department}


@router.get("/courses")
async def api_courses(access: Access = Depends(_drafter), db_session: AsyncSession = Depends(get_db_session)) -> dict:
    return {"courses": await svc.course_choices(db_session, access.org_id)}


@router.get("/course-image/{course_uuid}.jpg")
async def api_course_image(
    course_uuid: str = Path(..., max_length=100), db_session: AsyncSession = Depends(get_db_session)
) -> Response:
    jpeg = await campaigns_image.course_image(db_session, course_uuid)
    if jpeg is None:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@router.post("/preview")
async def api_preview(
    body: PreviewIn, access: Access = Depends(_drafter), db_session: AsyncSession = Depends(get_db_session)
) -> dict:
    """No writes."""
    department = access.head_department
    if body.campaign_uuid:
        department = (await svc.get_campaign(db_session, access, body.campaign_uuid, edit=True)).department
    data = await svc.content(db_session, access, _fields(body, access))
    people = await svc.load_people(db_session, access.org_id, data["course_ids"], data["people"], department)
    rendered, message = None, None
    if svc.site_url() is None:  # the counts need no links
        message = svc.NO_SITE
    else:
        rendered = await svc.sample_email(
            db_session, access.org_id, data["course_ids"], people, data["subject"], data["intro"]
        )
    return {
        "audience_count": len(people),
        "to_email_count": sum(1 for p in people if p.owed),
        "sample_html": rendered.html if rendered else None,
        "sample_subject": rendered.subject if rendered else None,
        "message": message,
    }


@router.get("/")
async def api_list(access: Access = Depends(_access), db_session: AsyncSession = Depends(get_db_session)) -> dict:
    found = await svc.list_campaigns(db_session, access)
    emailed = await svc.emailed_today(db_session, access.org_id)
    return {"campaigns": [await svc.describe(db_session, c, emailed) for c in found]}


@router.post("/")
async def api_create(
    body: CampaignIn, access: Access = Depends(_drafter), db_session: AsyncSession = Depends(get_db_session)
) -> dict:
    return await svc.describe(db_session, await svc.create(db_session, access, _fields(body, access)))


@router.get("/{campaign_uuid}")
async def api_get(
    campaign_uuid: str = CampaignUuid, access: Access = Depends(_access),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    return await svc.describe(db_session, await svc.get_campaign(db_session, access, campaign_uuid))


async def _after(db: AsyncSession, access: Access, campaign_uuid: str) -> dict:
    campaign = await svc.get_campaign(db, access, campaign_uuid)
    await db.refresh(campaign)
    return await svc.describe(db, campaign)


@router.put("/{campaign_uuid}")
async def api_put(
    body: CampaignPut, campaign_uuid: str = CampaignUuid, access: Access = Depends(_drafter),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid, edit=True)
    await svc.edit(db_session, access, campaign, _fields(body, access), body.version)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/test")
async def api_test(
    campaign_uuid: str = CampaignUuid, access: Access = Depends(_drafter),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid, edit=True)
    return await svc.send_test(db_session, access, campaign)


@router.post("/{campaign_uuid}/submit")
async def api_submit(
    body: VersionIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_head),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid, edit=True)
    await svc.submit(db_session, campaign, body.version)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/launch")
async def api_launch(
    body: ConfirmIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    await svc.launch(db_session, access, campaign, body.version, body.expected_count, body.expected_to_email)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/return")
async def api_return(
    body: ReturnIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    await svc.send_back(db_session, campaign, body.version, body.note)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/pause")
async def api_pause(
    body: VersionIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    await svc.pause(db_session, campaign, body.version)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/resume")
async def api_resume(
    body: ConfirmIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    await svc.resume(db_session, access, campaign, body.version, body.expected_count, body.expected_to_email)
    return await _after(db_session, access, campaign_uuid)


@router.post("/{campaign_uuid}/send-now")
async def api_send_now(
    campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """One short batch of today's emails; call again while ``remaining`` and ``sent`` are both above 0."""
    return await campaign_run.send_now(db_session, await svc.get_campaign(db_session, access, campaign_uuid))


@router.post("/{campaign_uuid}/cancel")
async def api_cancel(
    body: VersionIn, campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    await svc.cancel(db_session, campaign, body.version)
    return await _after(db_session, access, campaign_uuid)


@router.get("/{campaign_uuid}/results")
async def api_results(
    campaign_uuid: str = CampaignUuid, access: Access = Depends(_access),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    return await svc.results(db_session, await svc.get_campaign(db_session, access, campaign_uuid))


@router.get("/{campaign_uuid}/results.csv")
async def api_results_csv(
    campaign_uuid: str = CampaignUuid, access: Access = Depends(_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    campaign = await svc.get_campaign(db_session, access, campaign_uuid)
    data = await svc.results(db_session, campaign)
    return Response(
        content=svc.results_csv(data["outstanding"]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": NO_STORE,
            "Content-Disposition": f'attachment; filename="campaign-{campaign.id}.csv"',
        },
    )


@cron_router.post("/campaigns/run", dependencies=[Depends(require_cron_secret)])
async def api_run_campaigns(
    response: Response,
    dry_run: bool = Query(True, description="Preview only (default). A real send needs dry_run=false."),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Today's campaign emails for every org; counts only. Bounded and resumable: call again while ``remaining`` is
    above 0 or ``stop_reason`` is a limit (with ``remaining`` 0 only leaders' escalations are left)."""
    response.headers["Cache-Control"] = NO_STORE
    return await campaign_run.run_all(db_session, dry_run=dry_run)
