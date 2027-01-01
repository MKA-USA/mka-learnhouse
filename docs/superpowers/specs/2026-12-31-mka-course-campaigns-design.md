# Course campaigns: design

Status: approved by the owner 2026-12-31. Code facts were read from `origin/dev` on 2026-12-31.

## Why

When a course is mandatory, the national office needs everyone it applies to to sign in and finish by a date, without anyone running a script or chasing by hand. Today this is done by a job on one Mac, with plain emails nobody else can see or manage.

- Admin: "When a course is required, I want Ilm to chase people until they finish, so I can see who is left and step in."
- Officeholder: "When I owe several courses, I want one clear email showing each one and its date, so I can just start."

## Goals

1. Any required course can have its own due date, set beside "Required" in the course Audience panel.
2. One branded email per person with one card for each course they still owe.
3. Admins send. Department heads prepare a campaign for their own department and an admin approves it.
4. Reminders run on a schedule and stop for a person once they finish.
5. Real sign-in status, a "who is outstanding" list, and an escalation email to named leaders.

**First campaign:** the 32 National Amila mailboxes; Leadership Cybersecurity | Core (due 2027-01-31) and the Officeholders Foundation Course with a new due date.

## Non-goals (first version)

Members with personal accounts, unsubscribe and email preferences; a drag-and-drop email editor; open or click tracking; SMS or WhatsApp; changes to the annual compliance cycle, its Dec 1 deadline or its reports.

## Must never happen

- Two campaign emails to one person in one day, or the Mac job and Ilm both chasing the same people.
- A department head emailing anyone outside their department, or sending without approval.
- Mail to a non-`@mkausa.org` address.
- A real send from dev, or from production before the owner says so.

## Approaches considered

| Approach | Trade-off | Result |
|---|---|---|
| New Campaigns area in Ilm | Most work; fits any course; data stays in Ilm | **Owner picked this** |
| Extend annual compliance | Less work; limited to that roster and its one deadline; touches live reports | Rejected |
| Outside email tool | Best marketing features; names and progress leave Ilm; approvals still to build | Rejected |

**Frameworks checked (owner asked 2026-12-31):**

| Option | Finding | Decision |
|---|---|---|
| Ilm's own `services/email` blocks and layout | Already handles Outlook, mobile, right-to-left text, plain-text copy and org branding | **Use.** Add a course-card block |
| React Email editor (`@react-email/editor` 1.9.3) | MIT; uses TipTap ^3.32, Ilm has 3.35.2; renders in JavaScript while Ilm sends from Python | Later, if admins want free-form layouts |
| MJML (`mjml-python` 1.5.0) | Would be a second email system beside the one Ilm has | No |
| listmonk, Keila, Mautic, Dittofeed | Separate servers with their own copy of people; none knows course progress or the approval rule | No |
| LearnHouse newsletter | Enterprise only; absent in Ilm's `oss` mode (endpoints return 404) | Not available |
| Job queue (Celery etc.) | A daily GitHub cron that repeats the resumable sender until done is enough for about 1,500 people | No |

No new runtime dependency is needed.

## How it works

### Due date
Optional date on a course audience, allowed only when the mode is Required. It belongs to the course, so it is the same for everyone the course is required for. Only org admins can set or change it; course authors who can edit the audience see it read-only. Stored in a new table `mka_course_due` (course_id primary key, org_id, due_on, updated_by, updated_at). A date is a whole day ending at midnight in the existing cycle timezone.

### Campaign
Fields: name, subject, short intro message, courses (1 to 8, each published, required and with a due date), people filter (departments, levels, roles, in the same form as the audience rule), schedule, escalation recipients and dates, status, creator, approver.

Recipients are worked out at each send, never frozen: office accounts that match the filter **and** are in a chosen course's required audience **and** have not finished it. Each person sees only the courses that apply to them.

**Finished** means the same as in Compliance. For a course with a sign-off: the person has signed off. For any other course: every published lesson is done. The percentage on a card leaves out sign-off and contact-check steps, as Compliance does; all lessons done but no sign-off shows as "Sign-off needed".

**Audience changes after approval:** the approved number of people is stored. If a later send would reach more than 10% (and at least 5) more people than that, the campaign pauses and asks an admin to confirm.

Statuses: `draft` -> `pending_approval` -> `active` -> `finished`. An admin can send back to draft with a note, pause, resume or cancel. Admin-made campaigns skip approval. Any edit by a head after submitting returns it to draft. An admin edit to an active campaign applies from the next send.

### Who can do what

| Person | Can |
|---|---|
| Org admin, superadmin | Everything, for everyone |
| National department head (Mohtamim, Naib Mohtamim) | Draft, preview and submit for their own department; see results for their own department |
| National Sadr, Motamid and Aitmad office | See all results; cannot draft, approve or send |
| Everyone else, including maintainers, regional and Majlis Qaids, org API tokens | Nothing |

The server forces a head's department filter; the browser value is never trusted. Only `admin_role` and `superadmin` scope sources may approve or send. `resolve_scope` alone is not enough to find a head: some heads resolve to `all` with no department, and `filtered` also covers Qaids. So a head is identified by a separate lookup of their proven attributes (national level, role Mohtamim or Naib Mohtamim, department set).

### Schedule
- **Ramp up** (default): on launch; Tuesday and Friday until 10 days before the due date; every second day until 4 days before; then daily through the due date.
- **Weekly:** on launch, then every Tuesday, plus the day before and the due date.
- **Once:** on launch only.

**Catch-up:** a person's scheduled email that did not go out (send limit, outage, or they already had a campaign email that day) goes out on the next run, as one email, never several. Nothing is caught up after the last due date. This needs a record of the last covered schedule day per campaign and person.

With several courses, the nearest due date that has not passed sets the pace; overdue courses stay in the email as "Overdue" cards. After the last due date reminders stop, and the campaign finishes with a final escalation email.

### One email per person per day
If two active campaigns are due for someone on the same day, they get one email: subject and intro from the campaign with the earliest due date, cards from both with duplicates removed. Enforced by the send log's unique key `campaign:<date>:<email>`. Someone already emailed today is picked up the next day by the catch-up rule. Escalation emails are a separate report to leaders and do not count toward this limit.

### The email

```
  [MKA USA logo]

  Two courses to finish by January 31
  Assalamu Alaikum, <role title>.
  <intro message>

  +--------------------------------------------+
  | [course image, full width]                 |
  | Leadership Cybersecurity | Core            |
  | Not started            Due Sun, January 31 |
  | <one-line description>                     |
  | [ Start course ]                           |
  +--------------------------------------------+
  +--------------------------------------------+
  | [course image]                             |
  | Officeholders Foundation Course            |
  | 40% done               Due Sun, January 31 |
  | [ Continue ]                               |
  +--------------------------------------------+

  First time? Choose "Sign in with Google" and use <their address>.
  Questions? Reply to this email.
```

- Cards are ordered by due date, then title. Status is Not started, N% done, or Overdue.
- The "First time?" block appears only for people who have never signed in, and then sits above the cards.
- One column at every width. Works with images blocked: title, date and button are real text.
- Logo, colors, type and copy come from the MKA Brand Center (`get_design_tokens`, `check_copy`, `get_jamaat_spellings`). Claude does this design work; Qwen does not.
- A plain-text copy always goes with it.
- The page shell (fonts, header, footer) is a fork file. The shared layout fixes its own font and always ends with "via LearnHouse". The fork shell reuses the shared blocks for buttons and Outlook support.

### Sign-in status
"Signed in" means `user.last_login_at` is set, or the person has any course progress. An existing account alone does not count. People who last signed in before that field was recorded could look new; course progress covers most of them.

### Campaigns screen
New page `/dash/campaigns`:
- **List:** name, status, people, finished, next send. Admins see "Waiting for approval" first.
- **Editor:** courses, people, message, schedule, with a live preview for a real sample recipient, the exact number of people, and "Send me a test".
- **Results:** totals for never signed in, not started, in progress and finished; a searchable outstanding list; CSV export (admins only); send history with failures.

Launching shows the exact number of people and needs a confirmation. If the count changed since the preview, the server refuses and asks for a fresh look.

### Escalation
Dates and recipients are set per campaign. The email lists outstanding people by role title with sign-in state and progress per course. Recipients must be `@mkausa.org`. First campaign: the owner, Sadr and Motamid on Jan 15, 22 and 29.

### Sending
- Uses the existing `send_automation_email` (claim before send, retries, test redirect, pacing) with new kinds `campaign` and `campaign_escalation`, and a new switch `MKA_AUTOMATION_CAMPAIGNS_ENABLED`, off by default. That function must also pass the plain-text copy, and place its test banner inside `<body>` when given a full page (today it goes in front of the HTML).
- **From address:** Ilm always sends from its one configured system address; only the display name can change. Reply-To is it@mkausa.org.
- New cron endpoint `POST /mka/automation/campaigns/run` with the existing cron secret, dry run by default, called daily by a new `mka-` workflow for dev and production. One run stops at 400 emails or 90 seconds, so the workflow keeps calling until nothing remains, with a fixed upper limit on calls. Launch sends start on the next run, or at once through "Send now", which uses the same path.
- The existing weekly limit of one compliance reminder is unchanged. Campaigns have their own one-a-day limit. If annual compliance reminders are ever switched on, they must skip anyone who got a campaign email that day.

## Where the code goes

New files only: `db/mka_campaigns.py`, `services/mka/campaigns*.py`, `routers/mka_campaigns.py`, one migration, `components/mka/campaigns/`, `services/mka/campaigns.ts`, the page route and the workflow. Fork files changed: the audience panel and router, `automation_send.py`, `automation_config.py`, `db/mka_automation.py`.

Upstream files the owner approved changing (2026-12-31), each a small addition logged in `.codebase-memory/upstream-modifications.md`: `apps/api/src/router.py` (mount), `DashLeftMenu.tsx` and `DashMobileMenu.tsx` (menu entry). The card block lives in a fork file that builds on upstream's `Block` class, so the upstream email files are not edited.

Migrations run when the container starts, but a failed one is only logged and the app still starts. The release steps must check `/api/v1/mka/health/schema` after each deploy.

## Rollout

1. Build on dev with the test redirect on; check the email in Gmail web, iPhone Mail and Outlook. Test mode strips Reply-To, so that header is checked by an automated test and again on the first real send.
2. Owner approves the email as received.
3. Promote code, settings and migration to production with campaigns switched off.
4. With the owner's explicit OK: remove the Mac job `org.mkausa.cyber-reminders`, create the first campaign, then lift the production test redirect with receipts and annual reminders confirmed off.

The Mac job keeps covering reminders from Jan 5 until step 4.

## Done when

- Tests prove: one email a day across overlapping campaigns; a finished course leaves the next email; a head cannot reach another department or send; non-`@mkausa.org` addresses are refused; a repeated run sends nothing twice; schedule dates match the rules above; a capped run is completed by the next call; an overdue course beside a later one follows the later one's pace.
- A dry run on production data gives 32 people for the first campaign, with names matching the current list, less anyone finished.

## Owner decisions

- Officeholders Foundation Course due date: 2027-01-31. Compliance reports keep the original Dec 1 deadline.

## Left to the builder

Table and field details, endpoint shapes, component breakdown, test layout, image fallback when a thumbnail cannot be loaded from email.
