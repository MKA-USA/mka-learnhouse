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

The workflow `.github/workflows/mka-automation-cron.yaml` runs daily at 14:00 UTC. Its step **Write nightly goal
snapshots** calls `POST /api/v1/mka/automation/goal-snapshots/run?dry_run=<true|false>` with the header
`X-MKA-Cron-Secret`. The step is skipped with a notice if the secret is not set.

- It writes one row per program, region and majlis for the **previous UTC day**. Running twice for the same day just
  overwrites that day.
- Rows are counts and sums only, no member ids.
- **Dry-run.** The workflow uses the same switch as the rest of the cron: the repository variable
  `MKA_AUTOMATION_CRON_DRY_RUN`. Scheduled runs are dry unless it is exactly `false`. A dry run counts what it would
  write and **writes nothing**, so no snapshots exist until the variable is `false`.
- The log shows counts only: `goal-snapshots/run: HTTP 200 {dry_run, orgs, programs, rows}`. HTTP 500 means at least one
  org failed (`errors` in the answer); the others were still written. Check the API log for `goal snapshot failed`.
- The endpoint also needs `MKA_AUTOMATION_CRON_SECRET` set on the API (503 if unset, 401 if it differs from the GitHub secret).

### Run it by hand

From GitHub: Actions > "MKA Automation Cron" > Run workflow. Untick `dry_run` to write for real. This also runs the
other cron steps, so keep `kind` on a harmless choice if mail is switched on.

Directly (secret kept out of shell history; this example is a dry run):

```
read -rs S; printf 'header = "X-MKA-Cron-Secret: %s"\n' "$S" | curl --config - -X POST \
  "https://ilm-dev.mkausa.org/api/v1/mka/automation/goal-snapshots/run?dry_run=true"
```

Use `dry_run=false` to write. Without the parameter the endpoint defaults to dry run.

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

**On track vs pace.** After a quarter ends the page says **On track** (actual at or above target) or **Behind target**,
with the gap. During the quarter it shows **Ahead of / Behind pace**: the straight-line value expected by today's date.
Pace is a guide, not a result.

## CSV export

On a program report, **Download CSV** gives the same totals as the page for the chosen date and grouping (national,
region or majlis), for write-ups. Totals only, and only for your scope. If it fails: "Couldn't download the CSV. Try again."

## Troubleshooting

| You see | Meaning and fix |
|---|---|
| "Figures appear after the first nightly update." | No snapshot yet. Check the variable `MKA_AUTOMATION_CRON_DRY_RUN` is `false` and the cron step ran. Run it by hand. |
| Scores say "Not recorded" for old quarters | Expected. Scores exist only from the first snapshot. |
| Average score covers only a few members | Few have a graded result. The coverage count beside it says how many. |
| Percentages look low | Check "not claimed". Unclaimed members count as not started. |
| Rebuilt numbers changed after lessons were added | Rebuilt history uses today's lessons. Recorded figures do not change. |
| A milestone shows invalid | Its anchor lesson was deleted or unpublished. Pick another lesson. |
| "Not allowed" on a program | It belongs to another department or is outside your region or majlis. |
| Snapshot step fails with HTTP 503 or 401 | Cron secret unset on the API (503) or not matching the GitHub secret (401). |
| Snapshot step fails with HTTP 500 | One org failed. Read the API log for `goal snapshot failed`. Re-run the step. |
| Page missing from the menu | Your account has no report access. Ask an admin. |
