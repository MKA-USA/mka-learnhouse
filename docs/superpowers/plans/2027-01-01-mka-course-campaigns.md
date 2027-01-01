# Course Campaigns Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins can send one branded email per person, with a card for each required course they still owe, on a reminder schedule that stops when they finish.

**Architecture:** New fork-only tables, services, router and dashboard page. Recipients and progress are computed at send time from existing audience and trail data. All mail goes through the existing `send_automation_email` (claim before send, test redirect, pacing), started by a daily GitHub workflow.

**Tech Stack:** FastAPI, SQLModel, Alembic, pytest (`apps/api`); Next.js, TanStack Query, `components/ui`, bun test (`apps/web`); GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-31-mka-course-campaigns-design.md`

## Global Constraints

- Work only in `/Users/mamjed/Documents/GitHub/mka-learnhouse-campaigns`, branch `feature/mka-course-campaigns`.
- No new runtime dependency.
- Upstream files that may change, a few lines each, marked `MKA fork`: `apps/api/src/router.py`, `DashLeftMenu.tsx`, `DashMobileMenu.tsx`. Log each diff in `.codebase-memory/upstream-modifications.md`. Any other upstream edit: stop and ask.
- Recipients and escalation addresses must end in `@mkausa.org`.
- `MKA_AUTOMATION_CAMPAIGNS_ENABLED` is off by default; every run defaults to dry run.
- Dates are whole days in `automation_config.cycle_tz()`. Timestamps are naive UTC.
- Logs and cron responses carry counts only: no names or addresses.
- API tests: `cd apps/api && uv run --with greenlet pytest <path> -q`. Web: `cd apps/web && bun test --isolate ./tests/<file>`, `bun run lint:strict`, `bun run typecheck`.
- Use learnhouse-docs and codebase-memory MCPs for lookups. Qwen may write functions, never design (Tasks 4 and 9 are design).
- Every `gh` command passes `-R MKA-USA/mka-learnhouse`. `docs/superpowers` is gitignored, so add with `git add -f`.

## Review Focus

1. A course is unpublished, made opt-in, or loses its due date mid-campaign: its card disappears, and nobody gets an email with no cards. (Task 3)
2. Someone finishes between the preview and the send: they get no email. (Task 7)
3. Titles and intro text contain `|`, `<`, `&`, quotes or line breaks: shown literally in HTML, subject and plain text. (Task 4)
4. Two admins launch the same campaign at once: one succeeds, the other gets a 409. (Task 6)
5. Test sends on a server are followed by going live: test coverage never counts as a real send. (Task 7)

## File Structure

| File | Responsibility |
|---|---|
| `apps/api/src/db/mka_campaigns.py` | Tables |
| `apps/api/migrations/versions/mka_20270101_campaigns.py` | Migration |
| `apps/api/src/services/mka/campaign_schedule.py` | Pure date rules |
| `apps/api/src/services/mka/campaign_people.py` | Who owes what, sign-in state |
| `apps/api/src/services/mka/campaign_email.py` | Page shell, course card, both emails |
| `apps/api/src/services/mka/campaign_access.py` | Who may do what |
| `apps/api/src/services/mka/campaigns.py` | Create, edit, status changes, results |
| `apps/api/src/services/mka/campaign_run.py` | Sending run and escalation |
| `apps/api/src/routers/mka_campaigns.py` | HTTP endpoints |
| `apps/web/services/mka/campaigns.ts`, `campaigns.types.ts` | Typed client |
| `apps/web/components/mka/campaigns/` | List, editor, results, pure `logic.ts` |
| `apps/web/app/orgs/[orgslug]/dash/campaigns/` | Routes |
| `.github/workflows/mka-campaigns-cron.yaml` | Daily call, dev and production |

API tests go in `apps/api/src/tests/services/mka/test_campaign_*.py` and `apps/api/src/tests/routers/test_mka_campaigns_router.py`.

---

### Task 1: Tables, migration and switch

**Files:** Create `db/mka_campaigns.py`, the migration, `test_campaign_tables.py`. Modify `db/mka_automation.py`, `services/mka/automation_config.py`, and wherever `db/mka_goals.py` is registered for metadata and the schema health check.

**Produces:**
- `MkaCourseDue(course_id PK, org_id, due_on: date, updated_by, updated_at)`
- `MkaCampaign(id, campaign_uuid, org_id, name, subject, intro, course_ids: list[int] JSON, people: dict JSON {departments, levels, roles}, schedule, escalation_emails: list JSON, escalation_dates: list[ISO date] JSON, status, department: str|None, created_by, approved_by, approved_audience: int|None, launched_on: date|None, review_note, version: int default 1, created_at, updated_at)`
- `MkaCampaignCoverage(campaign_id, user_id, test_mode, covered_on: date)`, primary key on the first three
- `CAMPAIGN_STATUSES = ("draft","pending_approval","active","paused","finished","cancelled")`, `SCHEDULES = ("ramp","weekly","once")`, both as check constraints
- `SEND_KINDS` gains `"campaign"`, `"campaign_escalation"`, `"campaign_test"`; `campaigns_enabled() -> bool`; `feature_for_kind` maps all three to `"campaigns"`

Foreign keys: org and course cascade; user ids on campaigns are plain integers (as in `mka_course_audience`); `MkaCampaignCoverage.user_id` cascades. Revision `mka_20270101_campaigns`, down revision `mka_20261219_byok`, idempotent like that file.

- [ ] **Step 1: Write failing tests**

```python
def test_campaign_kinds_need_their_own_switch(monkeypatch):
    monkeypatch.setenv("MKA_AUTOMATION_ENABLED", "1")
    monkeypatch.delenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", raising=False)
    for kind in ("campaign", "campaign_escalation", "campaign_test"):
        assert cfg.feature_for_kind(kind) == "campaigns"
    assert cfg.feature_enabled("campaigns") is False
    monkeypatch.setenv("MKA_AUTOMATION_CAMPAIGNS_ENABLED", "1")
    assert cfg.feature_enabled("campaigns") is True
```
Plus `test_migration_matches_models`, following the goals migration test: upgrade creates the three tables with the model's columns, and a second upgrade is a no-op.

- [ ] **Step 2:** Run `test_campaign_tables.py`. Expected: FAIL (`feature_for_kind` returns None).
- [ ] **Step 3:** Implement. Add `campaigns_enabled` to `status_snapshot()`.
- [ ] **Step 4:** Run it with `test_automation_config.py`; `uv run alembic heads` shows one head. Expected: PASS.
- [ ] **Step 5:** Commit `feat(campaigns): tables, migration and off-by-default switch`.

### Task 2: Schedule rules

**Files:** Create `campaign_schedule.py`, `test_campaign_schedule.py`.

**Produces:**
- `schedule_days(schedule: str, launched_on: date, due_on: date) -> list[date]`
- `current_slot(schedule: str, launched_on: date, due_dates: list[date], today: date) -> date | None`: the latest scheduled day on or before `today`, paced by the nearest due date that is not before `today`; None when every due date has passed.
- `is_due(slot: date | None, covered_on: date | None) -> bool`

With `left = (due_on - day).days`, a ramp day is the launch day, or `left > 10` on a Tuesday or Friday, or `left in (10, 8, 6)`, or `left <= 4`.

- [ ] **Step 1: Write failing tests**

```python
D = date
def test_ramp():
    assert schedule_days("ramp", D(2027,1,12), D(2027,1,31)) == [D(2027,1,d) for d in (12,15,19,21,23,25,27,28,29,30,31)]
def test_weekly():
    assert schedule_days("weekly", D(2027,1,7), D(2027,1,31)) == [D(2027,1,d) for d in (7,12,19,26,30,31)]
def test_once():
    assert schedule_days("once", D(2027,1,7), D(2027,1,31)) == [D(2027,1,7)]
def test_overdue_course_does_not_set_the_pace():
    assert current_slot("ramp", D(2027,1,12), [D(2027,1,20), D(2027,2,28)], D(2027,1,24)) == D(2027,1,22)
def test_stops_after_last_due_date():
    assert current_slot("ramp", D(2027,1,12), [D(2027,1,31)], D(2027,2,1)) is None
def test_catch_up_is_one_email():
    slot = current_slot("ramp", D(2027,1,12), [D(2027,1,31)], D(2027,1,20))
    assert slot == D(2027,1,19) and is_due(slot, D(2027,1,12)) and not is_due(slot, D(2027,1,20))
```

- [ ] **Step 2:** Run. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the three pure functions.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit `feat(campaigns): reminder schedule rules`.

### Task 3: People, progress and sign-in state

**Files:** Create `campaign_people.py`, `test_campaign_people.py`. Modify `compliance.py`: extract the sign-off query from `load_progress` into `signoff_rows(db, org_id, assignment_ids, users) -> list[tuple[user_id, assignment_id, created]]` and use it there, behavior unchanged.

**Produces:**
```python
@dataclass(frozen=True)
class CourseState: course_id: int; title: str; due_on: date; status: str; lessons_done: int; lessons_total: int   # not_started | in_progress | signoff_needed | finished
@dataclass(frozen=True)
class Person: user_id: int; email: str; role_title: str; department: str | None; signed_in: bool; courses: tuple[CourseState, ...]
    # property: owed -> courses not finished, sorted by (due_on, title)
async def load_people(db, org_id: int, course_ids: list[int], people: dict, department: str | None = None) -> list[Person]
async def usable_courses(db, org_id: int, course_ids: list[int]) -> dict[int, tuple[Course, MkaCourseAudience, date]]
```

Rules:
- A usable course is published, has a `required` audience and a due date, and has at least one published lesson or a sign-off.
- Members come from `course_audience._members` (rename to public `members`), called once. Keep only people with a trusted viewer and an `@mkausa.org` address.
- An empty `people` filter means everyone in the course audiences. `department` is combined with AND and always wins.
- `load_people` includes finished people, so results can count them. People with no usable course are left out.
- The sign-off assignment comes from the newest `MkaComplianceCycleCourse` for that course. Sign-off and contact-check activities are excluded from the lesson counts.
- `signed_in` is `last_login_at` set, or any `TrailStep` in any course.
- A fixed number of queries whatever the number of people.

- [ ] **Step 1: Write failing tests**, using the world in `tests/routers/mka_compliance_world.py`:
  - `test_signoff_course_is_finished_only_when_signed`: all lessons done gives `signoff_needed` with `lessons_done == lessons_total`; after the sign-off, `finished`.
  - `test_plain_course_finishes_on_last_lesson`: 2 of 4 gives `in_progress` with counts 2 and 4; 4 of 4 gives `finished`.
  - `test_course_dropped_when_unpublished_optin_or_undated`: each case removes the course; a person whose only course is dropped is not returned.
  - `test_existing_account_is_not_signed_in`: no `last_login_at` and no steps is False; either one makes it True.
  - `test_department_cannot_be_widened`: `department="maal"` with `people={"departments": ["taleem"]}` returns nobody.
  - `test_outside_or_unproven_address_excluded`.
  - `test_query_count_is_constant`: the same number of queries for 5 and 50 people.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with `test_mka_compliance_router.py` and `test_mka_course_audience_router.py`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(campaigns): work out who owes which course`.

### Task 4: The emails (design task, main session only)

**Files:** Create `campaign_email.py`, `test_campaign_email.py`, golden files, and `apps/api/scripts/mka_preview_campaign_email.py` (writes HTML samples to a folder passed as an argument).

**Consumes:** `Person`, `CourseState`; `Block`, `Button`, `Ctx`, `esc`, `to_text` from `services/email/blocks.py`; `automation_templates.Rendered`.

**Produces:**
```python
@dataclass(frozen=True)
class Card: title: str; description: str; image_url: str | None; status: str; lessons_done: int; lessons_total: int; due_on: date; url: str
def render_campaign(*, subject: str, intro: str, role_title: str, email: str, signed_in: bool, cards: list[Card], today: date, contact: str, logo_url: str | None = None) -> Rendered
def render_escalation(*, campaign_name: str, rows: list[Person], counts: dict[str, int], today: date, url: str, logo_url: str | None = None) -> Rendered  # counts keys: never_signed_in, not_started, in_progress, finished; each person is in exactly one
```

- [ ] **Step 1:** Load the Brand Center's `get_brand_context`, `get_design_tokens`, `list_logos`, `get_culture_guardrails` and `get_jamaat_spellings`. Record the logo URL, colors and font stack as constants in the file.
- [ ] **Step 2: Write failing tests**
  - `test_cards_sorted_and_labelled`: due date then title; progress exactly `Not started, 13 lessons`, `5 of 13 lessons done`, `Lessons done, sign-off needed`; due line `Due Sunday, January 31` or `Was due ...`; buttons `Start the course`, `Sign off`, otherwise `Continue the course`.
  - `test_first_time_block_only_when_never_signed_in`: contains `Choose Google` and the person's address, above the first card.
  - `test_user_text_is_literal`: title `A | B <script>&"` and a two-line intro appear escaped in HTML and unescaped in text; the subject has no line break.
  - `test_works_without_images`: with `image_url=None` there is no `<img>` in the card, and title, date and button remain.
  - `test_no_cards_raises`: `ValueError`.
  - `test_single_full_document`: starts with `<!DOCTYPE html>`, one `<body`, no `LearnHouse` in the HTML or text.
  - `test_escalation_lists_role_titles`, and golden files for one, two and overdue cards.
- [ ] **Step 3:** Run. Expected: FAIL.
- [ ] **Step 4:** Implement the shell (600px, one column, light color scheme, Outlook button from `Button`) and a `CourseCard(Block)`. On dev, check that a required course's thumbnail URL returns 200 without signing in; if not, always use the no-image card and report it.
- [ ] **Step 5:** Run tests, `check_copy` on all fixed text and `check_color_pair` on each text/background pair. Render samples at 375px and 600px and look at the screenshots. Expected: PASS, no clipped text.
- [ ] **Step 6:** Commit `feat(campaigns): branded course card email`.

### Task 5: Sender accepts full pages and plain text

**Files:** Modify `automation_send.py`. Test: `test_automation_send_campaign.py`.

**Produces:** `send_automation_email(..., text_body: str | None = None)`. Existing callers and golden files are unchanged.

- [ ] **Step 1: Write failing tests**
  - `test_banner_goes_inside_body`: for a full page in test mode, the output starts with `<!DOCTYPE html>` and the banner is the first thing after the `<body ...>` tag. Fragments keep today's output.
  - `test_text_part_is_sent`: the transport receives `text`; in test mode its first line is `TEST MODE: this message would have gone to <address>.`
  - `test_reply_to_kept_when_live`: `Reply-To: it@mkausa.org` reaches the transport when no test recipient is set.
  - `test_campaign_kind_ignores_weekly_reminder_cap`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with every existing `test_automation_*` and `test_mka_automation_*` test. Expected: PASS.
- [ ] **Step 5:** Commit `feat(automation): support full-page emails with a text part`.

### Task 6: Campaign rules and endpoints

**Files:** Create `campaign_access.py`, `campaigns.py`, `routers/mka_campaigns.py`, `test_mka_campaigns_router.py`. Modify `router.py` (import and mount at `/mka/campaigns`), `mka_course_audience.py` (due date).

**Produces:**
```python
@dataclass(frozen=True)
class Access: user_id: int; org_id: int; is_admin: bool; view_all: bool; department: str | None
async def resolve_access(request, current_user, org_id: int, db) -> Access   # 403 when none applies
```
- `is_admin`: `resolve_scope` source is `superadmin` or `admin_role`. `view_all`: admin, or source `attributes`.
- `department`: from the person's own proven, non-stale attributes: level `national`, role `mohtamim` or `naib_mohtamim`, department set. API tokens always get 403.

| Endpoint | Who | Notes |
|---|---|---|
| `GET /access` | any | `{can_view, is_admin, view_all, department}`; never 403, so the menu can use it |
| `GET /`, `GET /{uuid}` | viewers | heads see only their department's campaigns |
| `GET /courses` | admin, head | usable courses with due date and image |
| `POST /`, `PUT /{uuid}` | admin, head | PUT needs `version`; stale gives 409 |
| `POST /preview` | admin, head | `{audience_count, to_email_count, sample_html, sample_subject}`; no writes |
| `POST /{uuid}/test` | admin, head | sends to the caller's own address |
| `POST /{uuid}/submit` | head | draft to pending |
| `POST /{uuid}/launch` | admin | body `{version, expected_count}`; draft or pending to active |
| `POST /{uuid}/return` (note), `/pause`, `/resume`, `/cancel` | admin | resume stores the new audience count |
| `GET /{uuid}/results` | viewers | totals, outstanding people, send history |
| `GET /{uuid}/results.csv` | admin | cells starting with `= + - @`, tab or CR get a leading `'` |
| `PUT /mka/courses/{uuid}/audience/due` | admin | `{due_on: date or null}`; 422 unless the audience is required. Existing audience GET also returns `due_on` and `can_set_due` |

Limits: name 120, subject 150, intro 1,000 characters; 1 to 8 courses; up to 10 escalation addresses and 10 dates. Launch needs at least one usable course due today or later. A head's `department` is set by the server on create and on every read of recipients. A head editing a pending campaign returns it to draft. Status changes use `UPDATE ... WHERE status = :from AND version = :v`, so only one caller wins. The `due_on` row is deleted if the audience is removed or becomes opt-in.

- [ ] **Step 1: Write failing tests**
  - `test_access_matrix`: admin, superadmin, national Mohtamim, Sadr, Motamid, maintainer, regional Qaid, learner and API token against every endpoint, matching the spec's table.
  - `test_maintainer_who_is_mohtamim_is_a_head_not_an_admin`.
  - `test_head_cannot_widen_department`: a payload naming another department saves and previews only their own.
  - `test_head_cannot_launch`, `test_head_edit_returns_pending_to_draft`.
  - `test_double_launch_one_wins`: 200 then 409. `test_launch_refused_when_count_changed`: 409.
  - `test_rejects_outside_escalation_address`: `a@gmail.com` and `a@mkausa.org.evil.com` give 422.
  - `test_due_date_admin_only_and_required_only`, `test_due_date_removed_with_audience`.
  - `test_csv_formula_cells_are_neutralised`, `test_other_org_campaign_is_404`.
- [ ] **Step 2:** Run. Expected: FAIL (404s).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with the course audience and `security_mka` tests. Expected: PASS.
- [ ] **Step 5:** Log the `router.py` diff. Commit `feat(campaigns): campaign API with head drafts and admin approval`.

### Task 7: The sending run

**Files:** Create `campaign_run.py`, `test_campaign_run.py`. Modify `routers/mka_campaigns.py`, and `automation_reminders.py` (skip anyone with a real `campaign` send that day).

**Produces:**
```python
async def run_org(db, org_id: int, *, dry_run: bool, now: datetime, only_campaign_id: int | None = None, budget: SendBudget | None = None) -> dict
async def run_all(db, *, dry_run: bool, now: datetime | None = None) -> dict
# {dry_run, would_send, sent, failed, already_handled, remaining, paused, finished, escalations, stop_reason}
```
Endpoints: `POST /mka/automation/campaigns/run?dry_run=true` (cron secret) and `POST /mka/campaigns/{uuid}/send-now` (admin, active only, same function with `only_campaign_id`).

Order of one run:
1. Pause any active campaign whose audience (finished people included) has grown by at least 5 and by more than 10% over `approved_audience`.
2. For each person, collect the active campaigns whose `current_slot` is due against their coverage. With `only_campaign_id`, only people due in that campaign, still adding cards from their other due campaigns.
3. Re-read that person's progress just before sending and skip if nothing is owed. Send one email: subject and intro from the campaign with the earliest owed due date, cards merged by course id. Key `campaign:<YYYY-MM-DD>:<email>`.
4. On `sent`, write coverage (today, with `test_mode`) for every campaign included. On `already_handled`, write nothing, so the next day's run picks them up. On `failed`, write nothing; stop trying an address after `reminder_max_address_failures()`.
5. Escalation: for the latest escalation date on or before today and no more than 3 days old, one email per leader, key `escalation:<campaign id>:<date>:<email>`.
6. After the last due date: send the final escalation, then set `finished`.

`remaining` counts people still due when the run stopped. A dry run writes nothing at all.

- [ ] **Step 1: Write failing tests** (transport stubbed, `now` injected)
  - `test_overlapping_campaigns_send_one_email`: two campaigns sharing a course give 1 email, 3 distinct cards, both covered.
  - `test_repeat_run_sends_nothing`.
  - `test_finished_course_leaves_next_email`, `test_finished_between_selection_and_send_gets_nothing`.
  - `test_capped_run_is_completed_by_next_call`: 5 people and a limit of 2 give `remaining` 3, 1, 0, with 5 distinct recipients.
  - `test_second_campaign_same_day_goes_next_day`.
  - `test_missed_days_give_one_email`.
  - `test_test_mode_coverage_does_not_count_live`.
  - `test_growth_pauses`: approved 50 and now 56 pauses; 55 does not; approved 10 and now 14 does not.
  - `test_escalation_once_per_date_and_final_then_finished`.
  - `test_dry_run_writes_nothing`, `test_switch_off_sends_nothing`.
  - `test_run_needs_cron_secret`: 401 when wrong, 503 when unset.
  - `test_compliance_reminder_skips_person_emailed_today`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run with all `test_automation_reminders*` tests. Expected: PASS.
- [ ] **Step 5:** Commit `feat(campaigns): daily run, catch-up and escalation`.

### Task 8: Due date in the Audience panel

**Files:** Modify `components/mka/course-audience/CourseAudiencePanel.tsx`, `logic.ts`, `services/mka/courseAudience.ts`. Test: `tests/mka-course-audience.test.mjs`.

**Produces:** `saveCourseDue(courseUuid: string, dueOn: string | null, token?: string)`; `dueText(dueOn: string | null, today: string): string`.

- [ ] **Step 1: Write failing tests**: `dueText("2027-01-31","2027-01-21")` is `Due January 31, 2027 (10 days left)`; `("2027-01-31","2027-01-31")` is `Due today`; `("2027-01-31","2027-02-02")` is `Was due January 31, 2027`; `(null, ...)` is `No due date`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Add a date input shown only when Required is the saved mode. When `can_set_due` is false, show the text only. Save separately from the audience, so changing a date never re-enrolls anyone.
- [ ] **Step 4:** Run the test, lint:strict on changed files, and typecheck. Expected: PASS.
- [ ] **Step 5:** Commit `feat(campaigns): course due date in the audience panel`.

### Task 9: Campaigns screen (design task, main session only)

**Files:** Create `services/mka/campaigns.ts`, `campaigns.types.ts`; `components/mka/campaigns/{CampaignsHome,CampaignEditor,CampaignResults,LaunchDialog}.tsx`, `logic.ts`; routes `dash/campaigns/page.tsx`, `dash/campaigns/[campaignuuid]/page.tsx`, both wrapped in `PrivacyBoundary` like the goals page. Modify both menu files. Tests: `tests/mka-campaigns-logic.test.mjs`, plus API contract fixtures made the way `test_mka_audience_contract_dump.py` does.

**Consumes:** Task 6 endpoints; menu entry `Campaigns`, icon `Megaphone`, shown when `/access` returns `can_view`.

- [ ] **Step 1: Write failing tests** for `logic.ts`:
  - `nextSendText(campaign, today)`; `statusLabel("pending_approval") === "Waiting for approval"`.
  - `allowedActions(campaign, access)`: a head on a draft gets `edit, preview, test, submit`; an admin on a pending campaign gets `edit, preview, test, launch, return, cancel`; a viewer gets none.
  - `launchText(32, 2) === "Email 32 people about 2 courses?"`, with singular forms for 1.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Build the screens from `components/ui`:
  - **List:** waiting-for-approval first, then active, drafts, ended.
  - **Editor:** one column of fields beside a live preview in a sandboxed `<iframe sandbox="" srcdoc>`, stacked on phones. Shows the exact count, and a 409 as "The list of people changed. Check the new count."
  - **Results:** four totals, a searchable outstanding list, send history with failures, CSV button for admins. "Send now" repeats while `remaining > 0` and progress is being made.
  - Loading, empty, error and no-access states for each.
- [ ] **Step 4:** Run tests, lint:strict and typecheck. Run the app locally as admin, head and viewer, and check screenshots at 375px and 1280px, including keyboard use of the launch dialog. Expected: PASS.
- [ ] **Step 5:** Log both menu diffs. Commit `feat(campaigns): campaigns screen`.

### Task 10: Daily workflow, runbook and final checks

**Files:** Create `.github/workflows/mka-campaigns-cron.yaml`, `docs/runbooks/mka-course-campaigns.md`. Modify `DEVLOG.md`, `custom/ops/promote.py` and the compose files if they list automation variables by name.

- [ ] **Step 1:** Write the workflow: daily `0 14 * * *` and manual, with separate `development` and `production` jobs using the secrets and `curl --config -` pattern of `mka-automation-cron.yaml`. Dry run unless `MKA_CAMPAIGNS_DRY_RUN` (dev) or `MKA_CAMPAIGNS_DRY_RUN_PROD` is exactly `false`. Repeat while `remaining > 0`, at most 20 calls, stopping if a call sends nothing. A 404 from production is a notice until the feature is released there. Print counts only. Run `actionlint`.
- [ ] **Step 2:** Write the runbook: switches, approving and pausing, checking `/api/v1/mka/health/schema`, and going live in this order: confirm receipts and reminders are off; dry run returns the expected people; unload and remove `org.mkausa.cyber-reminders` from the Mac; create the campaign; remove the production test recipient; launch. Rollback: turn the campaigns switch off.
- [ ] **Step 3:** Run the full API and web suites, lint:strict on changed files, typecheck, and the `migrations` CI equivalent. Expected: no failures that are not already on `origin/dev`; list any that are.
- [ ] **Step 4:** Fresh whole-branch review on `opus`, focused on authorization, double sends and the going-live path. Fix what it confirms.
- [ ] **Step 5:** Add the DEVLOG entry. Commit `docs(campaigns): runbook and daily workflow`.

**Stop here.** Pushing and opening a PR to `dev`, setting dev variables, and everything on production each need the owner's go-ahead.
