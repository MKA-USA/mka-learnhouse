"""MKA fork: the campaign sending run, used by the daily cron call and by "Send now" (spec
2026-12-31-mka-course-campaigns-design.md).

Order of one run, per org:

1. Load every active campaign; pause one whose audience has grown too far past the approved number.
2. Choose the people who owe a course in a campaign whose current send day has not reached them yet.
3. One email per person and day (key ``campaign:<day>:<email>``), after reading that person's progress again.
4. Coverage for every campaign in that email. Nobody else gets coverage, so the next day's run catches them up.
5. The leaders' escalation that is due (key ``escalation:<campaign id>:<date>:<email>``).
6. After the last due date: one final escalation, then the campaign is ``finished``.

The day is worked out once, from ``now``, in the compliance timezone. Every call is bounded by its ``SendBudget`` and
can be repeated: a repeat continues with the people still due. Logs and reports carry ids and counts only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.mka_automation import MkaAutomationSendLog
from src.db.mka_campaigns import MkaCampaign, MkaCampaignCoverage, MkaCourseDue
from src.services.mka import automation_config as cfg
from src.services.mka import campaign_people as cp
from src.services.mka import campaigns as svc
from src.services.mka.automation_reminders import current_instant, cycle_today
from src.services.mka.automation_send import (
    STALE_CLAIM_MARK,
    TEST_KEY_PREFIX,
    SendBudget,
    campaign_dedupe_key,
    campaign_emails_on,
    current_mode_is_test,
    failing_addresses,
    send_automation_email,
)
from src.services.mka.campaign_email import render_escalation
from src.services.mka.campaign_schedule import current_slot, is_due

logger = logging.getLogger(__name__)

GROWTH_MIN = 5  # people over the approved number, and also more than 10% over it
ESCALATION_MAX_AGE_DAYS = 3
# "Send now" answers a browser through a proxy: each call stays short and the page calls again for the rest.
SEND_NOW_MAX_SENDS, SEND_NOW_SECONDS = 40, 20.0
COUNTS = ("would_send", "sent", "failed", "already_handled", "remaining", "paused", "finished", "escalations", "errors",
          "left_out", "unconfirmed", "failed_today", "broken_courses")
STOPPED = ("budget_exhausted", "disabled")
# An email already logged today, by its status; anything else there is "already_handled".
TRIED_TODAY = {"queued": "unconfirmed", "failed": "failed_today"}


def _report(dry_run: bool) -> dict:
    """``remaining``: people still due and not tried in this call. ``failed``: emails, leaders' included.
    ``errors``: campaigns or orgs that could not be processed at all. People and leaders who are due but get nothing
    are counted once each: ``left_out`` (the address failed too often), ``unconfirmed`` (claimed: a crash, or another
    call is sending it), ``failed_today`` (waits for tomorrow) and ``already_handled`` (people emailed today).
    ``broken_courses``: active campaigns with a course they can no longer email about. ``test_mode``: every email goes
    to the test address (which is never reported). ``sending_off``: why a real run would send nothing, or None."""
    return {"dry_run": dry_run, "test_mode": current_mode_is_test(), "sending_off": svc.sending_off(), **dict.fromkeys(COUNTS, 0), "stop_reason": None}


@dataclass(frozen=True)
class _Campaign:
    """Plain values: a rollback after one person's failure expires every loaded ORM row."""

    id: int
    org_id: int
    campaign_uuid: str
    version: int
    status: str
    name: str
    subject: str
    intro: str
    course_ids: list
    people: dict
    schedule: str
    department: Optional[str]
    approved_audience: Optional[int]
    launched_on: Optional[date]
    escalation_emails: list
    escalation_dates: list


def _grew(approved: Optional[int], count: int) -> bool:
    """An active campaign without an approved number was never approved: treat it as grown."""
    if approved is None:
        return True
    more = count - approved
    return more >= GROWTH_MIN and more * 10 > approved


async def _cover(db: AsyncSession, campaign_ids: list[int], user_id: int, day: date, test_mode: bool) -> None:
    table = MkaCampaignCoverage
    for campaign_id in campaign_ids:
        change = (
            update(table)
            .where(table.campaign_id == campaign_id, table.user_id == user_id, table.test_mode == test_mode)  # type: ignore[arg-type]
            .values(covered_on=day)
            .execution_options(synchronize_session=False)
        )
        if (await db.execute(change)).rowcount:
            continue
        try:
            async with db.begin_nested():
                db.add(table(campaign_id=campaign_id, user_id=user_id, test_mode=test_mode, covered_on=day))
        except IntegrityError:  # another run added it in between
            await db.execute(change)
    await db.commit()


class _Run:
    def __init__(
        self, db: AsyncSession, org_id: int, *, dry_run: bool, now: datetime, only: Optional[int], budget: SendBudget,
        site: str,
    ) -> None:
        self.db, self.org_id, self.dry_run, self.now, self.only = db, org_id, dry_run, now, only
        self.budget, self.site = budget, site
        self.today = cycle_today(now)
        self.test_mode = current_mode_is_test()
        self.report = _report(dry_run)
        midnight = datetime(self.today.year, self.today.month, self.today.day, tzinfo=cfg.cycle_tz())
        self.day_start = midnight.astimezone(timezone.utc).replace(tzinfo=None)  # the send log holds naive UTC

    async def go(self) -> dict:
        rows = (
            await self.db.execute(
                select(MkaCampaign)
                .where(MkaCampaign.org_id == self.org_id, MkaCampaign.status == "active")
                .order_by(MkaCampaign.id)  # type: ignore[arg-type]
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        campaigns = [_Campaign(**{f.name: getattr(row, f.name) for f in fields(_Campaign)}) for row in rows]

        running, over = [], []  # (campaign, its people, its send day), (campaign, last due date)
        for campaign in campaigns:
            try:
                last = await self._last_due(campaign)
                if last is not None and last < self.today:
                    if await self._undated(campaign):  # finishing can't be undone: hold it until an admin decides
                        self.report["broken_courses"] += self._reported(campaign)
                        continue
                    over.append((campaign, last))
                    continue
                usable = await cp.usable_courses(self.db, self.org_id, campaign.course_ids, self.today)
                self.report["broken_courses"] += self._reported(campaign) and len(usable) < len(set(campaign.course_ids))
                if (plan := await self._plan(campaign, usable)) is not None:
                    running.append((campaign, *plan))
            except Exception as exc:
                await self._broken(campaign, exc)
        await self._mail_people(running)
        for campaign, last in [(c, None) for c, _people, _slot in running] + over:
            if self.only not in (None, campaign.id):
                continue
            try:
                await self._close(campaign, last)
            except Exception as exc:
                await self._broken(campaign, exc)
        return self.report

    def _reported(self, campaign: _Campaign) -> bool:
        """Send now looks at every campaign but answers for its own only; the others are in the log and on their page."""
        return self.only in (None, campaign.id)

    async def _broken(self, campaign: _Campaign, exc: Exception) -> None:
        await self.db.rollback()
        self.report["errors"] += self._reported(campaign)
        logger.error("campaign run: campaign=%s failed (%s)", campaign.id, type(exc).__name__)

    def _stop(self, reason: Optional[str]) -> None:
        self.report["stop_reason"] = self.report["stop_reason"] or reason

    # --- which campaigns ------------------------------------------------------------------------------------

    async def _last_due(self, campaign: _Campaign) -> Optional[date]:
        """From the due dates themselves, not the usable courses: a course unpublished for a while must not end the
        campaign early."""
        due = MkaCourseDue
        return (
            await self.db.execute(
                select(func.max(due.due_on)).where(due.org_id == self.org_id, due.course_id.in_(campaign.course_ids))  # type: ignore[attr-defined]
            )
        ).scalar_one()

    async def _undated(self, campaign: _Campaign) -> bool:
        """A selected course lost its due date: it was made optional, or its audience or date was removed."""
        due = MkaCourseDue
        dated = (
            await self.db.execute(
                select(func.count()).select_from(due).where(due.org_id == self.org_id, due.course_id.in_(campaign.course_ids))  # type: ignore[attr-defined]
            )
        ).scalar_one()
        return dated < len(set(campaign.course_ids))

    async def _people(self, campaign: _Campaign, user_id: Optional[int] = None) -> list[cp.Person]:
        return await cp.load_people(
            self.db, self.org_id, campaign.course_ids, campaign.people, campaign.department,
            day=self.today, user_id=user_id,
        )

    async def _plan(self, campaign: _Campaign, usable: dict) -> Optional[tuple[list[cp.Person], Optional[date]]]:
        """(everyone in the campaign, the send day now due), or ``None`` when the campaign was paused."""
        people = await self._people(campaign)
        if _grew(campaign.approved_audience, len(people)):
            if await self._set_status(campaign, "paused"):
                self.report["paused"] += self._reported(campaign)
                logger.warning("campaign run: campaign=%s paused, its audience grew", campaign.id)
            return None
        if campaign.launched_on is None:
            return people, None
        dues = [due for _course, _audience, due in usable.values()]
        return people, current_slot(campaign.schedule, campaign.launched_on, dues, self.today)

    async def _set_status(self, campaign: _Campaign, status: str) -> bool:
        if self.dry_run:
            return True
        try:
            await svc.update_if_unchanged(self.db, campaign, campaign.version, status=status)
        except HTTPException:  # somebody changed it meanwhile: the next call looks at it again
            return False
        return True

    async def _unchanged(self, campaigns: list[_Campaign]) -> tuple[list[_Campaign], bool]:
        """(campaigns still active as loaded, whether one is active but was edited)."""
        c = MkaCampaign
        rows = await self.db.execute(
            select(c.id, c.version).where(c.id.in_([x.id for x in campaigns]), c.status == "active")  # type: ignore[union-attr]
        )
        active = dict(rows.all())
        return (
            [x for x in campaigns if active.get(x.id) == x.version],
            any(x.id in active and active[x.id] != x.version for x in campaigns),
        )

    # --- the people -------------------------------------------------------------------------------------------

    async def _mail_people(self, running: list) -> None:
        due: dict[int, list[_Campaign]] = {}
        email_of: dict[int, str] = {}
        table = MkaCampaignCoverage
        for campaign, people, slot in running:
            if slot is None:
                continue
            rows = await self.db.execute(
                select(table.user_id, table.covered_on).where(
                    table.campaign_id == campaign.id, table.test_mode == self.test_mode
                )
            )
            covered = dict(rows.all())
            for p in people:
                if p.owed and is_due(slot, covered.get(p.user_id)):
                    due.setdefault(p.user_id, []).append(campaign)
                    email_of[p.user_id] = p.email.strip().lower()
        if self.only is not None:
            due = {uid: found for uid, found in due.items() if any(c.id == self.only for c in found)}
        if not due:
            return

        # Anyone tried today waits for tomorrow. A failed or unfinished attempt may have been delivered, and the next
        # day's run catches up anyway.
        handled = await campaign_emails_on(self.db, self.org_id, self.today, test_mode=self.test_mode)
        fails = await failing_addresses(
            self.db, self.org_id, test_mode=self.test_mode, now=self.now, kinds=("campaign",)
        )
        limit = cfg.reminder_max_address_failures()
        waiting = [uid for uid in due if email_of[uid] not in handled]
        for uid in due:
            if email_of[uid] in handled:
                self.report[TRIED_TODAY.get(handled[email_of[uid]], "already_handled")] += 1
        pending = [uid for uid in waiting if fails.get(email_of[uid], 0) < limit]
        self.report["left_out"] += len(waiting) - len(pending)
        if len(pending) < len(waiting):
            logger.warning("campaign run: org=%s %s failing addresses left out", self.org_id, len(waiting) - len(pending))
        # Addresses that failed before go last, so they cannot stop the run for everybody else.
        pending.sort(key=lambda uid: (fails.get(email_of[uid], 0) > 0, uid))
        if not pending:
            return
        usable, images = await self._cards(sorted({i for uid in pending for c in due[uid] for i in c.course_ids}))

        for index, uid in enumerate(pending):
            if not self.dry_run and not self.budget.can_send():
                self._stop(self.budget.stop_reason)
                self.report["remaining"] += len(pending) - index
                return
            try:
                status, reason = await self._mail(uid, due[uid], usable, images)
            except Exception as exc:
                await self.db.rollback()
                self.report["failed"] += 1
                logger.error(
                    "campaign run: user=%s campaigns=%s failed (%s)", uid, [c.id for c in due[uid]], type(exc).__name__
                )
                continue
            if status in STOPPED:
                self._stop(reason)
                self.report["remaining"] += len(pending) - index
                return
            key = {"dry_run": "would_send", "suppressed": "already_handled"}.get(status, status)
            if key in self.report:
                self.report[key] += 1

    async def _cards(self, course_ids: list[int]) -> tuple[dict, dict]:
        """(courses as plain values, picture per course), once per run."""
        usable = await cp.usable_courses(self.db, self.org_id, course_ids, self.today)
        plain = {
            cid: (SimpleNamespace(course_uuid=course.course_uuid, description=course.description), None, due)
            for cid, (course, _audience, due) in usable.items()
        }
        try:
            images = await svc.card_images(self.db, self.org_id, usable, self.site)
        except Exception as exc:  # a card works without its picture
            await self.db.rollback()
            logger.warning("campaign run: org=%s no course pictures (%s)", self.org_id, type(exc).__name__)
            images = {}
        return plain, images

    async def _mail(
        self, uid: int, campaigns: list[_Campaign], usable: dict, images: dict
    ) -> tuple[str, Optional[str]]:
        """Send this person's one email. (status, reason); "remaining" and "skipped" are ours, the rest the sender's."""
        campaigns, edited = await self._unchanged(campaigns)
        if edited:  # its people or wording changed since they were chosen: leave it to the next call
            return "remaining", None
        owing: list[tuple[_Campaign, cp.Person]] = []
        for campaign in campaigns:
            for p in await self._people(campaign, uid):
                p = replace(p, courses=tuple(c for c in p.courses if c.course_id in usable))
                if p.owed:
                    owing.append((campaign, p))
        if not owing or (self.only is not None and all(c.id != self.only for c, _ in owing)):
            return "skipped", None
        lead, person = min(owing, key=lambda pair: (pair[1].owed[0].due_on, pair[0].id))
        courses = {c.course_id: c for _, p in owing for c in p.courses}
        person = replace(person, courses=tuple(courses.values()))
        email = person.email.strip().lower()
        mail = svc.render_for(
            person, subject=lead.subject, intro=lead.intro, usable=usable, images=images, site=self.site,
            day=self.today,
        )
        key = campaign_dedupe_key(self.today, email)
        result = await send_automation_email(
            self.db, org_id=self.org_id, kind="campaign", dedupe_key=key,
            to_email=email, user_id=uid, subject=mail.subject, html_body=mail.html, text_body=mail.text,
            headers=svc.HEADERS, dry_run=self.dry_run, budget=self.budget, now=self.now, no_retry_since=self.day_start,
        )
        if result.status == "already_handled":
            return await self._earlier("campaign", key), None
        if result.status == "sent":
            ids = [c.id for c, _ in owing]
            try:
                await _cover(self.db, ids, uid, self.today, result.test_mode)
            except Exception as exc:  # it left: today's key still blocks a second one
                await self.db.rollback()
                logger.error("campaign run: user=%s campaigns=%s coverage not saved (%s)", uid, ids, type(exc).__name__)
        return result.status, result.reason

    # --- the leaders --------------------------------------------------------------------------------------------

    async def _close(self, campaign: _Campaign, last_due: Optional[date]) -> None:
        """Send the escalation that is due. ``last_due`` is set once every due date has passed: then it is the final
        one, dated the day after, and the campaign finishes when every leader has been dealt with. Never in test mode: the
        leaders themselves got nothing, and finishing can't be undone."""
        final = last_due is not None
        if final:
            on: Optional[date] = last_due + timedelta(days=1)  # type: ignore[operator]
        else:
            on = max(
                (d for d in map(date.fromisoformat, campaign.escalation_dates)
                 if (campaign.launched_on or d) <= d <= self.today
                 and (self.today - d).days <= ESCALATION_MAX_AGE_DAYS),
                default=None,
            )
        if on is None or not (await self._unchanged([campaign]))[0]:
            return
        done = await self._escalate(campaign, on)
        if final and done and not self.test_mode and await self._set_status(campaign, "finished"):
            self.report["finished"] += 1

    async def _escalate(self, campaign: _Campaign, on: date) -> bool:
        """One email per leader for the date ``on``. True when nobody is left to send to, today or later."""
        leaders = [e for e in (x.strip().lower() for x in campaign.escalation_emails) if e.endswith(cp.RECIPIENT_DOMAIN)]
        prefix = f"escalation:{campaign.id}:{on.isoformat()}:"
        log = MkaAutomationSendLog
        rows = await self.db.execute(
            select(log.intended_email, log.status, log.error, log.created_at).where(
                log.org_id == self.org_id, log.kind == "campaign_escalation", log.test_mode == self.test_mode,
                log.dedupe_key.in_([self._key(prefix + e) for e in leaders]),  # type: ignore[attr-defined]
            )
        )
        logged = {email: rest for email, *rest in rows.all()}
        fails = await failing_addresses(
            self.db, self.org_id, test_mode=self.test_mode, now=self.now, kinds=("campaign_escalation",)
        )
        limit = cfg.reminder_max_address_failures()
        done, pending = True, []
        for email in dict.fromkeys(leaders):
            status, error, created = logged.get(email, (None, None, None))
            if status in ("sent", "suppressed"):
                continue
            if status is not None and created >= self.day_start:  # tried today: it may have been delivered
                self.report["unconfirmed" if status == "queued" else "failed_today"] += 1
                done = False
            elif status == "queued" and error == STALE_CLAIM_MARK:  # crashed twice: never sent again
                self.report["unconfirmed"] += 1
            elif fails.get(email, 0) >= limit:
                self.report["left_out"] += 1
            else:
                pending.append(email)
        if not pending:
            return done
        if not self.dry_run and not self.budget.can_send():
            self._stop(self.budget.stop_reason)
            return False
        people = await self._people(campaign)
        mail = render_escalation(
            campaign_name=campaign.name, rows=people, counts=svc.people_counts(people), today=self.today,
            url=f"{self.site}/dash/campaigns/{campaign.campaign_uuid}", logo_url=svc.logo_url(self.site),
        )
        for email in pending:
            try:
                result = await send_automation_email(
                    self.db, org_id=self.org_id, kind="campaign_escalation", dedupe_key=prefix + email, to_email=email,
                    subject=mail.subject, html_body=mail.html, text_body=mail.text, headers=svc.HEADERS,
                    dry_run=self.dry_run, budget=self.budget, now=self.now, no_retry_since=self.day_start,
                )
                status = result.status
                if status == "already_handled":
                    status = await self._earlier("campaign_escalation", prefix + email)
            except Exception as exc:
                await self.db.rollback()
                self.report["failed"] += 1
                done = False
                logger.error("campaign run: campaign=%s one leader failed (%s)", campaign.id, type(exc).__name__)
                continue
            if status in ("sent", "dry_run"):
                self.report["escalations"] += 1
            elif status in STOPPED:
                self._stop(result.reason)
                return False
            elif status in ("failed", "failed_today", "unconfirmed"):
                done = False
                self.report[status] += 1
        return done

    def _key(self, key: str) -> str:
        return (TEST_KEY_PREFIX if self.test_mode else "") + key

    async def _earlier(self, kind: str, key: str) -> str:
        """What to report when another call took this email first."""
        log = MkaAutomationSendLog
        status = (
            await self.db.execute(
                select(log.status).where(log.org_id == self.org_id, log.kind == kind, log.dedupe_key == self._key(key))
            )
        ).scalars().first()
        return TRIED_TODAY.get(status, "already_handled")  # type: ignore[arg-type]


async def run_org(
    db: AsyncSession, org_id: int, *, dry_run: bool, now: datetime, only_campaign_id: Optional[int] = None,
    budget: Optional[SendBudget] = None,
) -> dict:
    """One run for one org (see the module docstring). A dry run needs no switch and writes nothing."""
    budget = budget or SendBudget()
    reason = None if dry_run else svc.sending_off()
    site = svc.site_url()
    if reason is None and not site:
        reason = "no_site"
    if reason is not None:
        return {**_report(dry_run), "stop_reason": reason}
    return await _Run(
        db, org_id, dry_run=dry_run, now=now, only=only_campaign_id, budget=budget, site=site  # type: ignore[arg-type]
    ).go()


async def run_all(db: AsyncSession, *, dry_run: bool, now: Optional[datetime] = None) -> dict:
    """Every org with an active campaign. The budget is per call, not per org."""
    moment, budget, total = now or current_instant(), SendBudget(), _report(dry_run)
    if not dry_run and (reason := svc.sending_off()):
        return {**total, "stop_reason": reason}
    org_ids = (
        await db.execute(select(MkaCampaign.org_id).where(MkaCampaign.status == "active").distinct())
    ).scalars().all()
    for org_id in sorted(org_ids):
        try:
            report = await run_org(db, org_id, dry_run=dry_run, now=moment, budget=budget)
        except Exception as exc:  # one broken org must not stop the others
            await db.rollback()
            total["errors"] += 1
            logger.error("campaign run: org=%s failed (%s)", org_id, type(exc).__name__)
            continue
        for key in COUNTS:
            total[key] += report[key]
        total["stop_reason"] = total["stop_reason"] or report["stop_reason"]
    return total


async def send_now(db: AsyncSession, campaign: MkaCampaign) -> dict:
    """An admin's "Send now": today's run for one campaign, in a batch short enough for a browser request."""
    svc.require_status(campaign, ("active",))
    if svc.sending_off():
        raise svc.conflict("sending_off", "Campaign email is switched off on this server.")
    svc.require_site()
    budget = SendBudget(
        max_sends=min(cfg.run_send_cap(), SEND_NOW_MAX_SENDS),
        time_budget_seconds=min(cfg.run_time_budget_seconds(), SEND_NOW_SECONDS),
    )
    return await run_org(
        db, campaign.org_id, dry_run=False, now=current_instant(), only_campaign_id=campaign.id, budget=budget
    )
