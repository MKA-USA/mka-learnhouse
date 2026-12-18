# MKA department goals: runbook

Design record: `docs/superpowers/specs/2026-12-17-mka-department-goals.md`.
For MKA admins and department heads. Page: **Department goals** (`/dash/goals`).

## What the page is for

It shows how far Khuddam are through a department's training, so a department head can set a goal for a quarter and see
if the national, regional and majlis numbers are on the way there. It shows totals only. It never lists member names.
For names, use the member report (the page links to it).

A **program** is one department's training for one term (for example Taleem, 2026-27). It holds one or more courses,
an objective, milestones and quarterly targets.

## Who can see what

| Role | Sees | Can edit |
|---|---|---|
| Department head | Their own department's programs, all of Khuddam | Their own programs, milestones and targets |
| Admin / national | Every department, national view | Everything |
| Regional Qaid | Every department's programs, only their own region | Nothing (read-only) |
| Qaid (majlis) | Every department's programs, only their own majlis | Nothing (read-only) |

Anyone else gets "not allowed". A program you may not see looks the same as one that does not exist. API tokens can read
but never write. Opening a report is logged as totals only.

## What each number means

All numbers count the **active Khuddam roster** in your view. Members who have not yet claimed their account count as
**not started**. They are in the bottom of every percentage, so a low number can mean "not claimed yet" and not "not
learning". The page also shows how many are claimed, not claimed and unconfirmed, so you can tell which it is.

- **Reached milestone.** A milestone is "lessons 1 to N" (pick a lesson or a chapter). A member reached it when they
  finished every lesson up to that point. Percent of the roster.
- **Completed.** Finished every published lesson in the program. Percent of the roster.
- **Lessons completed.** Total lessons finished by everyone in the view. A count, not a percent.
- **Average progress.** Each member's share of lessons finished, averaged over the whole roster. An unclaimed member is 0.
- **Average score.** The average, over members who have a graded result, of each member's average percent. It shows
  coverage next to it (for example 40 of 4,500 scored). Members with no score are left out of the average.
- **% passed.** Per graded assignment: members who passed, divided by the whole roster. Unclaimed members count as not passed.

If a program changes its lessons, old quarters rebuilt from history are measured against today's lessons.

## Scores: what counts

Scores come **only from graded assignments** (a QUIZ assignment with auto-grading on). Quiz blocks placed inside a lesson
are **not** counted: LearnHouse does not save the answers. Course authors who want a score in this page must make the quiz
a graded assignment. The program settings screen warns when a program has none.

A retry overwrites the earlier try, so past scores cannot be rebuilt. **Scores exist only for today and for days with a
nightly snapshot, from the first snapshot on.** Earlier quarter ends show "Not recorded" for scores. Nothing is estimated.

## "Recorded" vs "Rebuilt from history"

Each tile has a badge.

- **Recorded.** The figure was written down by the nightly snapshot on that day. It is exact for that day, with the
  roster and lessons as they were then.
- **Rebuilt from history.** No snapshot exists for that date, so the page works it out from lesson completion times.
  Caveats: it uses **today's roster** (it does not know who was active last quarter) and **today's lessons**. Scores are
  never rebuilt.
- **Not recorded.** Nothing to show for that date (for example scores before the first snapshot).

Quarter ends (MKA term year): Q1 31 Jan, Q2 30 Apr, Q3 31 Jul, Q4 31 Oct. Cutoffs are the end of the day in UTC.

## The nightly snapshot

The workflow `.github/workflows/mka-automation-cron.yaml` runs daily at 14:00 UTC. The step **Write nightly goal
snapshots (dev)** and the separate job **goal-snapshots-prod** call `POST <base>/api/v1/mka/automation/goal-snapshots/run?dry_run=<true|false>`
with the header `X-MKA-Cron-Secret`. Dev is `https://ilm-dev.mkausa.org`, production is `https://ilm.mkausa.org`.
Production is the real site, so its step must be on before the feature is promoted, or reports there stay "Rebuilt from
history" for good and scores are never recorded.

The production job runs in the `production` environment on the default branch (`dev`) only. Restrict that environment to the
default branch (deployment branches) and, optionally, add required reviewers (a reviewer then has to approve each nightly run, so
leave them off for an unattended cron). Settings:

| Name | Kind | Meaning |
|---|---|---|
| `MKA_AUTOMATION_CRON_SECRET` | secret | Dev. Step skipped with a notice when unset. |
| `MKA_AUTOMATION_CRON_SECRET_PROD` | secret | Production. Same value as `MKA_AUTOMATION_CRON_SECRET` on the production API. Job skipped with a notice when unset. Store it ONLY in the GitHub `production` environment (Settings > Environments > production), never as a repository secret or in `development`. |
| `MKA_GOAL_SNAPSHOTS_DRY_RUN` | variable | Dry-run switch for BOTH snapshot steps. Scheduled runs are dry unless it is exactly `false` (unset = dry). |
| `MKA_AUTOMATION_CRON_DRY_RUN` | variable | The switch for the other cron steps (receipts, retention, reminders). It no longer affects snapshots, so snapshots can be on while mail is still off. |

- It writes one row per program, region and majlis for the **previous UTC day**. Running twice for the same day just
  overwrites that day.
- Rows are counts and sums only, no member ids.
- A dry run counts what it would write and **writes nothing**, so no snapshots exist until `MKA_GOAL_SNAPSHOTS_DRY_RUN`
  is `false`.
- The log shows counts only: `goal-snapshots/run: HTTP 200 {dry_run, orgs, programs, rows}`. HTTP 500 means at least one
  org failed (`errors` in the answer); the others were still written. Check the API log for `goal snapshot failed`.
- The endpoint also needs `MKA_AUTOMATION_CRON_SECRET` set on the API (503 if unset, 401 if it differs from the GitHub secret).
- Scores are read at run time, so they describe **yesterday only**. Only the run for yesterday stores them.

### Backfill a missed day

GitHub sometimes drops or delays a scheduled run. A missed snapshot cannot be rebuilt later, except without scores, so
fill the gap as soon as you notice (most important for a quarter end: 31 Jan, 30 Apr, 31 Jul, 31 Oct).

From GitHub: Actions > "MKA Automation Cron" > Run workflow. Set `goal_snapshot_day` to the missed day (YYYY-MM-DD,
before today UTC) and untick `goal_snapshots_dry_run`. Dispatch inputs are separate from the scheduled variable. The
run also does the other cron steps with their own `dry_run` input, which defaults to a dry run. Directly: add
`&day=YYYY-MM-DD` to the URL below.

- The day must be before today (UTC), or the answer is 422.
- A backfilled day (anything other than yesterday) stores **no scores**. The snapshot is marked `scores_recorded=false`
  and the page shows scores for that date as "Not recorded", never as zero. Counts and lesson progress are rebuilt from
  lesson completion times as usual.
- A backfill never overwrites a day whose scores were already recorded: that program is skipped and counted in `skipped` in the answer.
- Run the endpoint on the **day after** a quarter end (the normal run does this), so that yesterday is the quarter end
  and its scores are kept. A backfill the day after that loses the scores for that quarter.

### Run it by hand

Directly (secret kept out of shell history; this example is a dry run against dev):

```
read -rs S; printf 'header = "X-MKA-Cron-Secret: %s"\n' "$S" | curl --config - -X POST \
  "https://ilm-dev.mkausa.org/api/v1/mka/automation/goal-snapshots/run?dry_run=true"
```

Use `dry_run=false` to write, and `&day=YYYY-MM-DD` to backfill. Without `dry_run` the endpoint defaults to dry run.
For production use `https://ilm.mkausa.org` and the production secret.

## Set up a program (department head or admin)

1. Open **Department goals**, then **New program**. Pick the term, give an objective in plain words (for example
   "Every Khuddam finishes the Taleem basics by October").
2. Add the courses (member-wide courses of your department) and put them in order.
3. Add **milestones**: pick a lesson, or a chapter (which means all lessons up to that chapter's last lesson). Milestones
   are tied to the lesson, so reordering is safe. If that lesson is deleted or unpublished, the milestone shows as
   invalid. Fix or remove it.
4. Set **quarterly targets**: a value for each quarter and metric (reached milestone, completed, lessons, average
   progress, average score, % passed for one assignment). Targets are national only. Reports work without targets.
5. Next term: **Copy to next term** carries over courses and milestones, with new targets.

**On track vs pace.** Once a quarter has ended (its last day has passed) the page says **On track** (actual at or above
target) or **Behind target**, with the gap. A report dated at a past quarter end gives that verdict, and each program card
on the department home shows the last closed quarter as "Q<n> result". During the quarter (and on its last day) it shows
**Ahead of / Behind pace**: the straight-line value expected by that date. Pace is a guide, not a result. The home page
lists the current term; use the term picker for the previous one (for example to read last year's Q4 result after 1 November).

## CSV export

On a program report, **Download CSV** gives the same totals as the page for the chosen date and grouping (national,
region or majlis), for write-ups. Totals only, and only for your scope. If it fails: "Couldn't download the CSV. Try again."

## Troubleshooting

| You see | Meaning and fix |
|---|---|
| "Figures appear after the first nightly update." | No snapshot yet. Check the variable `MKA_GOAL_SNAPSHOTS_DRY_RUN` is `false`, the secret for that site is set, and the cron step ran. Run it by hand. |
| Scores say "Not recorded" for old quarters | Expected. Scores exist only from the first snapshot, and a backfilled day stores none. |
| Average score covers only a few members | Few have a graded result. The coverage count beside it says how many. |
| Percentages look low | Check "not claimed". Unclaimed members count as not started. |
| Rebuilt numbers changed after lessons were added | Rebuilt history uses today's lessons. Recorded figures do not change. |
| A milestone shows invalid | Its anchor lesson was deleted or unpublished. Pick another lesson. |
| "Not allowed" on a program | It belongs to another department or is outside your region or majlis. |
| Snapshot step fails with HTTP 503 or 401 | Cron secret unset on the API (503) or not matching the GitHub secret (401). |
| Snapshot step fails with HTTP 500 | One org failed. Read the API log for `goal snapshot failed`. Re-run the step. |
| Page missing from the menu | Your account has no report access. Ask an admin. |
