"""MKA fork: course campaigns, the rules behind /mka/campaigns (spec 2026-12-31-mka-course-campaigns-design.md).

Who may call what is ``campaign_access``; who is mailed is ``campaign_people``. Every lookup is limited to one org, and
every read of recipients is limited to the campaign's department, which only the server sets. The card and counts
helpers here are what preview, test send and the daily run all use, so they send the same email.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Iterable, Optional
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, update
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_automation import MkaAutomationSendLog, utcnow
from src.db.mka_campaigns import MkaCampaign, MkaCampaignCoverage, MkaCourseDue
from src.db.organizations import Organization
from src.db.users import User
from src.services.email import utils as email_utils
from src.services.courses.thumbnails import thumbnail_status
from src.services.mka import automation_config as cfg
from src.services.mka import automation_send, campaign_people as cp, campaign_schedule, compliance, course_audience
from src.services.mka.automation_reminders import current_instant, cycle_today
from src.services.mka.automation_send import campaign_emails_on, current_mode_is_test
from src.services.mka.automation_templates import Rendered
from src.services.mka.campaign_access import Access
from src.services.mka.campaign_email import Card, render_campaign
from src.services.mka.campaigns_image import safe_id, usable_name
from src.services.mka.compliance_scoring import csv_cell

CONTACT = "it@mkausa.org"
HEADERS = {"Reply-To": CONTACT}
HISTORY_LIMIT = 500
ENDED = ("finished", "cancelled")
COUNT_KEYS = ("never_signed_in", "not_started", "in_progress", "finished")


def today() -> date:
    return date.fromisoformat(compliance.today())


def sending_off() -> Optional[str]:
    """Why nothing can be sent on this server right now, or ``None``."""
    if not cfg.campaigns_enabled():
        return "feature_off"
    try:
        cfg.test_recipient()
    except cfg.InvalidTestRecipient:
        return "invalid_test_recipient"
    return None


def sending() -> str:
    """"on", "test" (every email goes to the test recipient) or "off"."""
    if sending_off():
        return "off"
    return "test" if cfg.test_recipient() else "on"


# --- the numbers ------------------------------------------------------------------------------------------


def group_of(person: cp.Person) -> str:
    """The one group a person counts in. Finished is tested first: someone can be finished and never signed in."""
    owed = person.owed
    if not owed:
        return "finished"
    if not person.signed_in:
        return "never_signed_in"
    if len(owed) == len(person.courses) and all(c.status == "not_started" for c in owed):
        return "not_started"
    return "in_progress"


def people_counts(people: list[cp.Person]) -> dict[str, int]:
    counts = dict.fromkeys(COUNT_KEYS, 0)
    for person in people:
        counts[group_of(person)] += 1
    return counts


async def load_people(
    db: AsyncSession, org_id: int, course_ids: list[int], people: dict, department: Optional[str]
) -> list[cp.Person]:
    try:
        return await cp.load_people(db, org_id, course_ids, people, department)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# --- the email --------------------------------------------------------------------------------------------


def site_url() -> Optional[str]:
    """The same request-free base URL the compliance reminders link to."""
    return email_utils._configured_frontend_base_url()


NO_SITE = "No site address is configured, so the email cannot be built."


def require_site() -> str:
    site = site_url()
    if not site:
        raise conflict("no_site", NO_SITE)
    return site


async def card_images(db: AsyncSession, org_id: int, usable: dict, site: Optional[str]) -> dict[int, Optional[str]]:
    """Picture URL per usable course; ``None`` when there is no stored thumbnail to shrink."""
    org = await db.get(Organization, org_id)
    images: dict[int, Optional[str]] = {}
    for course_id, (course, _audience, _due) in usable.items():
        name = course.thumbnail_image
        found = bool(site) and usable_name(name) and await thumbnail_status(org.org_uuid, course) == "ok"  # type: ignore[union-attr]
        images[course_id] = (
            f"{site}/api/v1/mka/campaigns/course-image/{course.course_uuid}.jpg" if found else None
        )
    return images


def logo_url(site: str) -> str:
    return f"{site}/emails/mka/mka-usa-logo-dark.png"


def cards_for(person: cp.Person, usable: dict, images: dict[int, Optional[str]], site: str) -> list[Card]:
    cards = []
    for state in person.owed:
        course = usable[state.course_id][0]
        uuid = course.course_uuid.removeprefix("course_")
        cards.append(Card(
            title=state.title, description=course.description or "", image_url=images.get(state.course_id),
            status=state.status, lessons_done=state.lessons_done, lessons_total=state.lessons_total,
            due_on=state.due_on, url=f"{site}/course/{quote(uuid, safe='')}",
        ))
    return cards


def render_for(
    person: cp.Person, *, subject: str, intro: str, usable: dict, images: dict, site: str, day: date
) -> Rendered:
    """The email ``person`` gets (they must still owe a course)."""
    return render_campaign(
        subject=subject, intro=intro, role_title=person.role_title, email=person.email, signed_in=person.signed_in,
        cards=cards_for(person, usable, images, site), today=day, contact=CONTACT,
        logo_url=logo_url(site),
    )


async def sample_email(
    db: AsyncSession, org_id: int, course_ids: list[int], people: list[cp.Person], subject: str, intro: str
) -> Optional[Rendered]:
    """The email of the first person who still owes something, or ``None`` when nobody does."""
    sample = next((p for p in people if p.owed), None)
    if sample is None:
        return None
    site = require_site()
    usable = await cp.usable_courses(db, org_id, course_ids)
    images = await card_images(db, org_id, usable, site)
    return render_for(sample, subject=subject, intro=intro, usable=usable, images=images, site=site, day=today())


# --- campaigns --------------------------------------------------------------------------------------------


def may_see(access: Access, campaign: MkaCampaign) -> bool:
    return access.view_all or (access.department is not None and campaign.department == access.department)


def may_edit(access: Access, campaign: MkaCampaign) -> bool:
    return access.is_admin or (access.department is not None and campaign.department == access.department)


async def get_campaign(db: AsyncSession, access: Access, campaign_uuid: str, *, edit: bool = False) -> MkaCampaign:
    """404 for a campaign of another org or one the caller cannot see; 403 for one they may only look at."""
    campaign = None
    if safe_id(campaign_uuid):
        campaign = (
            await db.execute(
                select(MkaCampaign).where(
                    MkaCampaign.campaign_uuid == campaign_uuid, MkaCampaign.org_id == access.org_id
                )
            )
        ).scalars().first()
    if campaign is None or not (may_see(access, campaign) or may_edit(access, campaign)):
        raise HTTPException(status_code=404, detail="Campaign not found")
    if edit and not may_edit(access, campaign):
        raise HTTPException(status_code=403, detail="This campaign belongs to another department")
    return campaign


async def list_campaigns(db: AsyncSession, access: Access) -> list[MkaCampaign]:
    query = select(MkaCampaign).where(MkaCampaign.org_id == access.org_id)
    if not access.view_all:  # resolve_access guarantees a department here
        query = query.where(MkaCampaign.department == access.department)
    return list((await db.execute(query.order_by(MkaCampaign.id.desc()))).scalars().all())  # type: ignore[union-attr, attr-defined]


def check_people(people: dict) -> dict:
    vocabulary = course_audience.vocabulary()
    for key, values in people.items():
        unknown = sorted(set(values) - vocabulary[key])
        if unknown:
            raise HTTPException(status_code=422, detail=f"people.{key} has unknown values: {', '.join(unknown)}")
    return {key: list(dict.fromkeys(values)) for key, values in people.items()}


async def check_courses(db: AsyncSession, org_id: int, course_ids: list[int]) -> list[int]:
    ids = list(dict.fromkeys(course_ids))
    usable = await cp.usable_courses(db, org_id, ids)
    bad = [i for i in ids if i not in usable]
    if bad:
        raise HTTPException(
            status_code=422,
            detail=f"Courses must be published, required and have a due date. Not usable: {bad}",
        )
    return ids


async def content(db: AsyncSession, access: Access, data: dict) -> dict:
    """The stored fields for a validated request body. A head's department filter is replaced by their own."""
    people = check_people(data["people"])
    if access.head_department is not None:
        people["departments"] = [access.head_department]
    return {
        **data,
        "people": people,
        "course_ids": await check_courses(db, access.org_id, data["course_ids"]),
        "escalation_dates": sorted({d.isoformat() for d in data["escalation_dates"]}),
        "escalation_emails": list(dict.fromkeys(data["escalation_emails"])),
    }


async def create(db: AsyncSession, access: Access, data: dict) -> MkaCampaign:
    campaign = MkaCampaign(
        campaign_uuid=f"campaign_{uuid4()}", org_id=access.org_id, department=access.head_department,
        created_by=access.user_id, **await content(db, access, data),
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def update_if_unchanged(db: AsyncSession, campaign, version: int, **values) -> None:
    """Write only if the campaign still has the status we read and the version the caller saw: one caller wins."""
    result = await db.execute(
        update(MkaCampaign)
        .where(
            MkaCampaign.id == campaign.id, MkaCampaign.org_id == campaign.org_id,
            MkaCampaign.status == campaign.status, MkaCampaign.version == version,
        )
        .values(version=version + 1, updated_at=utcnow(), **values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await db.rollback()
        raise conflict("stale_version", "Someone else changed this campaign. Reload it and try again.")
    await db.commit()


def conflict(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "message": message, **extra})


def require_status(campaign: MkaCampaign, allowed: Iterable[str]) -> None:
    if campaign.status not in allowed:
        raise conflict("bad_status", f"Not possible while the campaign is {campaign.status}.")


async def edit(db: AsyncSession, access: Access, campaign: MkaCampaign, data: dict, version: int) -> None:
    """An admin's edit keeps the status (an active campaign uses it from the next send). A head's edit of anything
    already submitted goes back to draft and needs approval again."""
    require_status(campaign, ("draft", "pending_approval", "active", "paused"))
    values = await content(db, access, data)
    if not access.is_admin and campaign.status != "draft":
        values.update(status="draft", approved_by=None, approved_audience=None)
    await update_if_unchanged(db, campaign, version, **values)


async def _confirmed_audience(
    db: AsyncSession, campaign: MkaCampaign, expected: int, expected_to_email: int, *, launching: bool
) -> int:
    """The audience count, when both numbers the admin saw are still right."""
    people = await load_people(db, campaign.org_id, campaign.course_ids, campaign.people, campaign.department)
    count, to_email = len(people), sum(1 for p in people if p.owed)
    if not count:
        raise HTTPException(status_code=422, detail="Nobody matches this campaign.")
    if launching and not to_email:
        raise HTTPException(status_code=422, detail="Everyone has already finished, so there is nobody to email.")
    if (count, to_email) != (expected, expected_to_email):
        raise conflict("count_changed", "The list of people changed. Check the new count.", audience_count=count,
                       to_email_count=to_email)
    return count


async def submit(db: AsyncSession, campaign: MkaCampaign, version: int) -> None:
    require_status(campaign, ("draft",))
    await update_if_unchanged(db, campaign, version, status="pending_approval", review_note=None)


async def send_back(db: AsyncSession, campaign: MkaCampaign, version: int, note: str) -> None:
    require_status(campaign, ("pending_approval",))
    await update_if_unchanged(db, campaign, version, status="draft", review_note=note or None)


async def launch(
    db: AsyncSession, access: Access, campaign: MkaCampaign, version: int, expected: int, expected_to_email: int
) -> None:
    require_status(campaign, ("draft", "pending_approval"))
    if version != campaign.version:
        raise conflict("stale_version", "Someone else changed this campaign. Reload it and try again.")
    day = today()
    usable = await cp.usable_courses(db, campaign.org_id, campaign.course_ids)
    if not any(due >= day for _course, _audience, due in usable.values()):
        raise HTTPException(status_code=422, detail="Launch needs a usable course that is due today or later")
    count = await _confirmed_audience(db, campaign, expected, expected_to_email, launching=True)
    await update_if_unchanged(
        db,
        campaign,
        version,
        status="active",
        approved_by=access.user_id,
        approved_audience=count,
        launched_on=day,
        review_note=None,
    )


async def pause(db: AsyncSession, campaign: MkaCampaign, version: int) -> None:
    require_status(campaign, ("active",))
    await update_if_unchanged(db, campaign, version, status="paused")


async def resume(
    db: AsyncSession, access: Access, campaign: MkaCampaign, version: int, expected: int, expected_to_email: int
) -> None:
    """The admin confirms the audience as it is now; that becomes the approved number."""
    require_status(campaign, ("paused",))
    if version != campaign.version:
        raise conflict("stale_version", "Someone else changed this campaign. Reload it and try again.")
    count = await _confirmed_audience(db, campaign, expected, expected_to_email, launching=False)
    approver = access.user_id
    await update_if_unchanged(db, campaign, version, status="active", approved_by=approver, approved_audience=count)


async def cancel(db: AsyncSession, campaign: MkaCampaign, version: int) -> None:
    require_status(campaign, ("draft", "pending_approval", "active", "paused"))
    await update_if_unchanged(db, campaign, version, status="cancelled")


# --- reading ----------------------------------------------------------------------------------------------


async def emailed_today(db: AsyncSession, org_id: int) -> dict[str, str]:
    """Campaign emails of today in the current mode, for :func:`describe` (the list reads them once)."""
    return await campaign_emails_on(db, org_id, cycle_today(current_instant()), test_mode=current_mode_is_test())


async def next_send(
    db: AsyncSession, campaign: MkaCampaign, due_dates: list[date], people: Optional[list[cp.Person]],
    emailed: Optional[dict[str, str]] = None,
) -> Optional[date]:
    """The day of the next daily run that will email somebody, for an active campaign."""
    owing = [p for p in people or [] if p.owed]
    if campaign.status != "active" or campaign.launched_on is None or not owing:
        return None
    now = current_instant()
    if emailed is None:
        emailed = await emailed_today(db, campaign.org_id)
    table = MkaCampaignCoverage
    rows = await db.execute(
        select(table.user_id, table.covered_on).where(
            table.campaign_id == campaign.id, table.test_mode == current_mode_is_test()
        )
    )
    covered = dict(rows.all())
    return campaign_schedule.next_email_day(
        campaign.schedule, campaign.launched_on, due_dates, cycle_today(now),
        campaign_schedule.next_run_day(now, cfg.cycle_tz()),
        [(covered.get(p.user_id), p.email.strip().lower() in emailed) for p in owing],
    )


async def describe(db: AsyncSession, campaign: MkaCampaign, emailed: Optional[dict[str, str]] = None) -> dict:
    usable = await cp.usable_courses(db, campaign.org_id, campaign.course_ids)
    people = None  # an ended campaign mails nobody: its numbers are on /results only
    if campaign.status not in ENDED:
        people = await load_people(db, campaign.org_id, campaign.course_ids, campaign.people, campaign.department)
    upcoming = await next_send(db, campaign, [due for _c, _a, due in usable.values()], people, emailed)
    fields = (
        "campaign_uuid", "name", "subject", "intro", "course_ids", "people", "schedule", "escalation_emails",
        "escalation_dates", "status", "department", "review_note", "version", "approved_audience",
    )
    return {
        **{f: getattr(campaign, f) for f in fields},
        "launched_on": campaign.launched_on.isoformat() if campaign.launched_on else None,
        "created_at": campaign.created_at.isoformat(),
        "updated_at": campaign.updated_at.isoformat(),
        "courses": [
            {"course_id": cid, "course_uuid": usable[cid][0].course_uuid, "name": usable[cid][0].name,
             "due_on": usable[cid][2].isoformat()}
            for cid in campaign.course_ids if cid in usable
        ],
        "unusable_course_ids": [cid for cid in campaign.course_ids if cid not in usable],
        "audience_count": None if people is None else len(people),
        "to_email_count": None if people is None else sum(1 for p in people if p.owed),
        "finished_count": None if people is None else sum(1 for p in people if not p.owed),
        "next_send": upcoming.isoformat() if upcoming else None,
        "sending": sending(),
    }


async def course_choices(db: AsyncSession, org_id: int) -> list[dict]:
    dated = (await db.execute(select(MkaCourseDue.course_id).where(MkaCourseDue.org_id == org_id))).scalars().all()
    usable = await cp.usable_courses(db, org_id, list(dated))
    images = await card_images(db, org_id, usable, site_url())
    unpublished = await cp.unpublished_signoffs(db, org_id, list(usable))
    return [
        {"course_id": cid, "course_uuid": course.course_uuid, "name": course.name, "due_on": due.isoformat(),
         "image_url": images[cid], "signoff_unpublished": cid in unpublished}
        for cid, (course, _audience, due) in sorted(usable.items(), key=lambda i: (i[1][2], i[1][0].name))
    ]


async def history(
    db: AsyncSession, campaign: MkaCampaign, people: list[cp.Person]
) -> tuple[list[dict], dict[str, int]]:
    """(rows, count per status over every matching row). Rows are the newest ``HISTORY_LIMIT`` plus the failed ones
    (up to the same number) however old, newest first: the reminders these people got since the launch (one email can
    cover several campaigns, so the send log holds no campaign id for them) and this campaign's escalations."""
    if campaign.launched_on is None:
        return [], {}
    since = datetime.combine(campaign.launched_on, time.min, tzinfo=cfg.cycle_tz())
    log = MkaAutomationSendLog
    key = f"escalation:{campaign.id}:%"
    matching = (
        log.org_id == campaign.org_id,
        log.created_at >= since.astimezone(timezone.utc).replace(tzinfo=None),
        or_(
            (log.kind == "campaign")
            & log.intended_email.in_([p.email.strip().lower() for p in people]),  # type: ignore[attr-defined]
            (log.kind == "campaign_escalation")
            & or_(log.dedupe_key.like(key), log.dedupe_key.like(automation_send.TEST_KEY_PREFIX + key)),  # type: ignore[attr-defined]
        ),
    )
    newest = (
        select(log)
        .where(*matching)
        .order_by(log.created_at.desc(), log.id.desc())  # type: ignore[attr-defined, union-attr]
        .limit(HISTORY_LIMIT)
    )
    found = {}
    for query in (newest, newest.where(log.status == "failed")):
        found.update({r.id: r for r in (await db.execute(query)).scalars().all()})
    totals = dict(
        (await db.execute(select(log.status, func.count()).where(*matching).group_by(log.status))).all()
    )
    rows = sorted(found.values(), key=lambda r: (r.created_at, r.id), reverse=True)
    return [
        {"kind": r.kind, "email": r.intended_email, "status": r.status, "error": r.error, "test_mode": r.test_mode,
         "created_at": r.created_at.isoformat(), "sent_at": r.sent_at.isoformat() if r.sent_at else None}
        for r in rows
    ], totals


async def results(db: AsyncSession, campaign: MkaCampaign) -> dict:
    people = await load_people(db, campaign.org_id, campaign.course_ids, campaign.people, campaign.department)
    rows, totals = await history(db, campaign, people)
    return {
        "total": len(people),
        "counts": people_counts(people),
        "outstanding": [
            {"user_id": p.user_id, "email": p.email, "role_title": p.role_title, "department": p.department,
             "signed_in": p.signed_in, "group": group_of(p),
             "courses": [
                 {"course_id": c.course_id, "title": c.title, "due_on": c.due_on.isoformat(), "status": c.status,
                  "lessons_done": c.lessons_done, "lessons_total": c.lessons_total}
                 for c in p.owed
             ]}
            for p in people if p.owed
        ],
        "history": rows,
        "history_totals": totals,
        "history_truncated": sum(totals.values()) > len(rows),
    }


def results_csv(outstanding: list[dict]) -> str:
    """One row per person and course still owed; cells that a spreadsheet would run are neutralised."""
    rows: list[list] = [["email", "role", "department", "signed_in", "group", "course", "status", "lessons_done",
                         "lessons_total", "due_on"]]
    for p in outstanding:
        rows += [
            [p["email"], p["role_title"], p["department"], "yes" if p["signed_in"] else "no", p["group"], c["title"],
             c["status"], c["lessons_done"], c["lessons_total"], c["due_on"]]
            for c in p["courses"]
        ]
    return "".join(",".join(csv_cell(cell) for cell in row) + "\r\n" for row in rows)


# --- the test send ----------------------------------------------------------------------------------------


async def send_test(db: AsyncSession, access: Access, campaign: MkaCampaign) -> dict:
    """Send the sample to the caller's own address only, as kind ``campaign_test``: it writes no coverage and is never
    counted as a reminder."""
    user = await db.get(User, access.user_id)
    address = (user.email or "").strip().lower()  # type: ignore[union-attr]
    if not address.endswith(cp.RECIPIENT_DOMAIN) or not cfg.valid_address(address):
        raise HTTPException(status_code=422, detail=f"A test can only be sent to an {cp.RECIPIENT_DOMAIN} address")
    people = await load_people(db, campaign.org_id, campaign.course_ids, campaign.people, campaign.department)
    rendered = await sample_email(db, campaign.org_id, campaign.course_ids, people, campaign.subject, campaign.intro)
    if rendered is None:
        raise HTTPException(status_code=422, detail="Nobody has a course left to finish, so there is nothing to show")
    result = await automation_send.send_automation_email(
        db, org_id=campaign.org_id, kind="campaign_test", dedupe_key=f"campaign_test:{campaign.id}:{uuid4().hex}",
        to_email=address, user_id=access.user_id, subject=rendered.subject, html_body=rendered.html,
        text_body=rendered.text, headers=HEADERS, dry_run=False,
    )
    if result.status == "disabled":
        raise conflict("sending_off", "Campaign email is switched off on this server.")
    if result.status != "sent":
        raise HTTPException(status_code=502, detail="The test email could not be sent")
    return {"status": result.status, "to": result.to, "test_mode": result.test_mode}
