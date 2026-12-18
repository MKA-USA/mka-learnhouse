# MKA Department goals: design

Status: **Implemented on the branch; under final review (amended R11, R13, R14/R19).** Branch `feature/mka-department-goals`, worktree `../mka-learnhouse-dept-goals`, base `origin/dev` b5e61e86.
Handoff: `~/Documents/mka-handoffs/2026-12-17-department-goals-reporting.md`.

## 1. Job

> When my department (Taleem first) runs a year-long program, such as an interactive course on a book with quizzes,
> I want to see how far all Khuddam nationwide have progressed. I want to see it over time and broken down by region and majlis.
> Then I can report against my yearly OKR and its quarterly targets, and push the regions that are behind.

- **Functional.** The department gets the four metrics as of any quarter end, nationally and by region and majlis, against the true roster.
  The roster includes unclaimed members, who have no account yet.
- **Social.** The Mohtamim reports to the Sadr/Naib Sadr and the Shura with numbers that survive scrutiny. Regions see where they stand.
- **Emotional.** The department head should feel "I know where we are". They should not be guessing from enrolment counts.
- **Today's workaround** is enrolment counts plus Reporting Center spreadsheets filled by hand. Neither knows who has not signed up.

**Not compliance.** Compliance asks "did each officeholder finish required training by a deadline". Department goals asks "how far
has the whole membership got against our targets". The two have separate pages, a separate nav item and separate language.
Department goals never uses "overdue" or "non-compliant". It uses "on track", "behind target" and "not claimed".

## 2. Grounding: completion time (step 1 evidence, origin/dev b5e61e86)

- **How a step is created.** A learner's lesson completion is `POST /trail/add_activity/{uuid}` (`routers/trail.py:147`). That calls
  `add_activity_to_trail` (`services/trail/trail.py:292`), which inserts
  `TrailStep(complete=True, creation_date=str(datetime.now()))` at lines 383-404. It does this only if no step exists yet.
  Enrolment creates a TrailRun only, with no steps (`trail.py:562-616`). Every TrailStep constructor sets `complete=True`.
- **What `creation_date` means.** It is the time of the **first completion** of that lesson. It is a VARCHAR
  (`db/trail_steps.py:51`) holding naive server-local time in the format `YYYY-MM-DD HH:MM:SS[.ffffff]`. It sorts lexically in
  time order, and `trail_counts.py:76` already relies on this.
- **When it is wrong:**
  1. Admin `complete_activity` and `complete_course` (`admin.py:789`, `980`) stamp the time of the admin's action.
  2. An assignment retry or reset flips `complete=False` (`assignments.py:3739`, `3914`). A later re-completion
     (`3270`, `3314`, `4511`) moves only `update_date`.
  3. Admin `uncomplete_activity` deletes the step (`admin.py:890`), so a re-completion gets a new date.
  4. The time has no timezone.
  5. The unique constraint on (trailrun, activity, user) may not exist on the live DB (`trail_steps.py:16-20`, unverified), so a
     member may have duplicate steps. Counting must use `DISTINCT activity_id`.
- **Decision (user, 2026-12-17): hybrid.**
  - **Before go-live,** history is reconstructed from `creation_date` and labelled `source: "reconstructed"` with these caveats.
  - **From go-live,** a nightly fork-side snapshot is the source of record (§5). A quarter-end figure comes from the
    snapshot taken that day and never changes afterwards (`source: "snapshot"`).
  - No upstream file is edited for this.

## 3. Units: programs and milestones

### Programs
A **program** is what a department tracks. It holds an ordered list of 1..n member-wide courses (`MkaMemberCourse`) of one
department, an optional objective (the O of the OKR), and its term (for example `2026-27`).

**In v1, with a reason.** Targets must attach to something stable. If they attach to a course, then splitting a book
across courses later (the Taleem case) would mean migrating targets. A one-course program is the default, and it is created
automatically when a course is marked member-wide (Q5). So the common case costs the department head nothing.

Lesson order across a program is the courses in program order, then `trail_counts.course_activities` order inside each
course (chapter order, then activity order; published lessons only). "Lesson N of the program" is therefore well defined.

### Milestones
A **milestone** is a named prefix of the program's lesson sequence: "through lesson N". It can be defined by picking a
lesson or by picking a chapter (which means every lesson up to and including that chapter's last lesson). A member reaches a
milestone by date X when every lesson in the prefix has a complete step whose completion time is at or before X.

- **Prefix only, not arbitrary lesson sets.** That is the stated need ("lessons 1-N"), and it keeps the SQL to one `CASE` per milestone.
- Milestones are stored by **activity id** (the last lesson), not by number. Reordering lessons therefore keeps the meaning, and
  a deleted or unpublished anchor lesson marks the milestone as `invalid` rather than silently shifting it.

## 4. Metrics

Notation:
- **R** is the active roster in the viewer's scope: `mka_member.active = true`, Khuddam rows only (the import already skips
  non-Khuddam rows), scoped as in `member_reports._scope_clauses`.
- **L** is the program's published lesson set at report time.
- `done(m, X)` is the number of distinct lessons in L that member m's linked personal account completed at or before X.
  It is 0 for unclaimed members (the "placeholder" roster rows). Office accounts are never linked (#77), so they never count.

| # | Metric | Numerator | Denominator | Unclaimed | Partly done |
|---|---|---|---|---|---|
| M1 | % reached milestone K by X | members in R with all of prefix(K) done by X | \|R\| | count in the denominator as not reached | not reached until the whole prefix is done |
| M2 | % completed program by X | members in R with done(m,X) = \|L\| (and \|L\| > 0) | \|R\| | not completed | not completed |
| M3 | Total lessons completed by X | Σ over R of done(m, X) | n/a (a count) | contribute 0 | contribute what they did |
| M4 | Average progress per member at X | Σ over R of done(m,X)/\|L\| | \|R\| | count as 0 % | count as their fraction |

Every result also carries `roster`, `claimed`, `not_claimed`, `unconfirmed` (a provisional link) and the state counts
(`not_started`, `in_progress`, `completed`) so a reader can see why a percentage is low. Each response also gives M4 among
claimed members only (`avg_progress_claimed`), labelled secondary, because "low because unclaimed" and "low because
inactive" call for different responses.

Caveats stated in the API and the UI:
- **L is today's lesson set.** If lessons are added mid-year, past quarters are recomputed against the new L when reconstructed.
  Snapshots keep the L that applied on their day.
- **R is today's roster.** Reconstructed history does not know who was active last quarter. Snapshots do.

## 4a. Scores (M5), added at the user's request on 2026-12-17

**Grounding (origin/dev):**
- **Inline lesson quiz blocks save nothing on the server.** `/ai/quiz/generate` stores only the generated questions, and no
  learner answers or scores are kept. Only **graded assignments** have scores.
- **Where a score lives.** `AssignmentUserSubmission` (`db/courses/assignments.py:557`) has one row per (user, assignment).
  `grade` is a raw sum. The percentage is `grade / Σ AssignmentTask.max_grade_value`, as in `compute_assignment_grade`
  (`services/courses/activities/assignments.py:1026`). Pass or fail uses `pass_threshold_percentage` (default 50).
  `Assignment.course_id` scopes a submission to the program.
- **When a score exists.** Auto-grading runs server-side for QUIZ, FORM, CODE, SHORT_ANSWER and NUMBER_ANSWER tasks when
  `auto_grading` is on. FILE_SUBMISSION and other types wait for an instructor. `ungraded` assignments never get a score.
- **Retries overwrite the row**, with no history (`assignments.py:3085`, `3769`), and `update_date` is the only timestamp.
  So **past scores cannot be reconstructed**.

**Consequences:**
- For a score to show up in Department goals, a course's quizzes must be **graded assignments** (QUIZ type with auto-grading),
  not inline lesson quiz blocks. This goes in the author guide and the program settings screen, which warns when a program
  has no graded assignments.
- **There is no reconstruction for scores.** Score values exist for today, and for any date that has a nightly snapshot (from
  go-live). Earlier quarter ends show "not recorded" for M5. They never show an approximation.

**Definitions.** Program assessments **A** are the assignments with `course_id` in the program's courses that are not `ungraded`.

| # | Metric | Definition |
|---|---|---|
| M5 | Average score | the mean over members in R with at least one GRADED submission in A of (that member's mean % across their GRADED submissions in A). The coverage is reported beside it: `scored` / \|R\|. |
| M5p | % of roster passed assessment a | members in R whose submission for a is GRADED with % ≥ a's pass threshold, divided by \|R\|. This is per assessment, in a table. |

- Unclaimed members and members without a graded submission are **outside M5's average** but **inside M5p's denominator**.
  The UI always shows coverage, so "average 92 %" from 40 members out of 4,500 cannot be mistaken for a national result.
- **Targets.** A target can be set on M5 (average score) and on M5p for one chosen assessment.
- **Queries.** One grouped query (submissions joined to the task max per assignment) adds a single query to `report`, so the
  report makes 5 queries.
- **Snapshots.** These store `scored_count`, `score_sum` (the sum of member means) and `passed` per assessment (JSON) per majlis.

## 5. As-of model and snapshots

- **`as_of`** is a date. The cutoff is the end of that day. Quarter ends follow the MKA term year (Brand Center
  `org-structure`, draft): Q1 Nov-Jan, Q2 Feb-Apr, Q3 May-Jul, Q4 Aug-Oct. For example, `2026-27` Q1 ends 2027-01-31. A date
  with no snapshot is reconstructed with the predicate `creation_date < '<as_of + 1 day>'` as a string comparison (portable to
  sqlite and Postgres, no cast needed).
- **Timezone.** Cutoffs are interpreted in the API server's clock, which is assumed to be UTC (to verify on dev). See open question Q4.
- **Snapshot table** `mka_goal_snapshot`. One row per (org, program, snapshot_date, region, majlis) with
  roster, claimed, unconfirmed, not_started, in_progress, completed, lessons_done_sum, progress_sum (a float sum of done/|L|),
  `lesson_count` (|L| that day), `milestones` (JSON: milestone_id → reached count), the score fields and `scores_recorded`.
  - **Scores are current-only (R6).** Only the run for **yesterday** stores them. A backfilled earlier day (`?day=`) stores
    zero scores with `scores_recorded=false`, and readers show M5/M5p for that date as "not recorded", never as 0.
  - Size is about 52 majlis × programs × 365 rows per year, which is small.
  - Rows are aggregates only, with no member ids. That keeps PII out of the snapshot table and outside the retention question.
- **Writer.** `POST /mka/automation/goal-snapshots/run`, authenticated with the cron secret and added to the existing daily cron
  workflow, on dev and on production (own secret). It writes **yesterday (UTC)** (R11) unless an optional `day` (before today, UTC;
  422 otherwise) backfills a missed day. It is idempotent per (program, date), so re-running a day overwrites that day. It has its
  own dry-run switch, `MKA_GOAL_SNAPSHOTS_DRY_RUN` (default dry), separate from the reminder switch.
- **Reader rule.** If a snapshot exists for (program, as_of), the report uses it (`source: "snapshot"`). Otherwise it reconstructs
  (`source: "reconstructed"`).
  - **Milestones created after a snapshot.** If a milestone did not exist on a snapshot's date, that milestone's value for the date
    is reconstructed and flagged per metric.
  - **Region totals from a snapshot** are summed from the majlis rows.

## 6. Targets (optional layer)

Table `mka_goal_target`: (org_id, program_id, term, quarter 1-4, metric M1|M2|M3|M4, milestone_id (M1 only), target_value,
updated_by, updated_at). Targets are **national only in v1**.

- **Who edits.** A department head edits their own department's targets. An admin edits any. Everyone else is read-only.
- **Display.** Target-vs-actual shows the actual, an on-track flag (actual ≥ target), and the gap.
  - **Closed quarter (R14, amended by R19).** The verdict ("On track" / "Behind target") applies when the date evaluated is on or
    after the quarter end **and** the quarter-end day has fully passed (`quarter_end < today UTC`). A report shows the targets of
    the quarter that contains `as_of`, so a report at a past quarter end gives the verdict. `GET /departments` also returns, per
    program, the term's most recently closed quarter with its targets judged from the snapshot at that end date (one query for all
    programs, scope-filtered; no snapshot means `no_data`). The program card shows them as "Q<n> result".
  - Otherwise the UI shows "pace", the straight-line expected value at the date evaluated.
- **Independence.** Reports never depend on targets. With no targets set, every screen still works.

## 7. Endpoints

All live under `/mka/goals` in a new router, `routers/mka_goals.py`. Services go in `services/mka/goals_*.py`.

| Method & path | Purpose | Who |
|---|---|---|
| GET `/departments?org_slug&term` | departments the viewer can see, each with its programs of the term (default current, validated) and headline (latest snapshot) plus last closed quarter targets | report viewers |
| GET `/programs/{uuid}` | program, its courses, milestones, objective | viewers in scope |
| POST `/programs`, PATCH/DELETE `/programs/{uuid}` | create or edit a program (courses must be member-wide and of the program's department) | department head (own department) or admin |
| POST/PATCH/DELETE `/programs/{uuid}/milestones[/{id}]` | milestones | same |
| GET `/programs/{uuid}/report?as_of&group=national\|region\|majlis` | M1-M5, M5p plus state counts at `as_of`, grouped | viewers in scope |
| GET `/programs/{uuid}/series?term=2026-27` | values at Q1-Q4 ends (past quarters only) plus today, national and by region | viewers in scope |
| GET/PUT `/programs/{uuid}/targets?term` | targets | read: viewers; write: department head (own) or admin |
| GET `/programs/{uuid}/report.csv?as_of` | the same aggregates as CSV, for OKR write-ups | viewers in scope |
| POST `/mka/automation/goal-snapshots/run?dry_run&day` | nightly snapshot (yesterday, or a backfilled day) | cron secret only |

**Query budget (R13).** The number of statements is constant in roster size, asserted with synthetic rosters of 10 and 1,000 members.
- `report` makes at most 11 queries: roster, milestones, program course ids and lessons (one lessons query per course),
  completion, scores and the snapshot lookup, plus the audit row. The grouped completion query returns per linked user
  `COUNT(DISTINCT activity) WHERE creation_date < cutoff` plus one `COUNT(DISTINCT CASE WHEN activity IN prefix(K) ...)`
  column per milestone.
- `series` adds one `CASE` column per cutoff to the same completion query (at most 15 queries in all).
- `GET /departments` never reconstructs: latest snapshot, the snapshot at the last closed quarter end, and the targets are one
  query each, however many programs are listed.

## 8. Scope, PII, audit

- **Scope.** `compliance_scope.resolve_scope`, unchanged.
  - **Department head** (`filtered`/`department`): sees programs of their department only. Another department's program is 403.
    An unknown uuid is also 403, through `_not_allowed`/`_id_scope`, so there is no existence oracle.
  - **Region or majlis viewer** (`filtered`/`region`|`majlis`): may read every department's program reports, restricted to their
    region or majlis rows, and may not edit. *(Open question Q2.)*
  - **Admin or national** (`all`): everything.
  - **`own` and `none`:** 403.
  - **API tokens:** read-only aggregates; writes are 403.
- **PII.** The goals endpoints return **aggregates only. No member rows, ever.** Drill-down links to the existing
  `/mka/members/report` for that course, which already enforces identity tiers and audit. This keeps the tier surface
  where it is tested. Small majlis cells are shown: majlis-tier viewers already see full PII for their own majlis, and higher
  tiers already see majlis rollups in the member report.
- **Audit.** Reads are recorded in `member_view_audit` with `action="view_goals"` and **fail open** for every tier, because they
  are aggregates, like `(admin, view_report)`. Target and program writes are recorded with who and when on the row itself (`updated_by`).
  *(Open question Q3: should majlis-tier goals reads fail closed for consistency?)*

## 9. UI

There is a new nav item, **"Department goals"** (`/dash/goals`). It needs pure-addition hook lines in `DashLeftMenu.tsx` and
`DashMobileMenu.tsx`, beside the existing Compliance hooks H1/H2. These are logged in `upstream-modifications.md`. The item is
visible when the scope is not `none`, and the API enforces access. Components go in `components/mka/goals/` and services in
`services/mka/goals.ts`. Department names come from the Brand Center canonical list (for example "Taleem").

1. **Department home.** One card per program. Each card shows the objective, headline M2/M4 as of today, the current-quarter
   target chips, and a "behind target" badge only after a quarter closes. Department heads and admins get a "New program"
   button. Admins see a department picker.
2. **Program report.**
   - An as-of control with quarter ends Q1-Q4 and today, plus a custom date.
   - Four metric tiles (M1 with a milestone picker), each with target-vs-actual where a target exists, and a source badge
     ("snapshot" or "reconstructed", with a tooltip giving the caveats).
   - A quarterly series chart for the national line plus regions.
   - A region table that is sortable, with gap-to-target, followed by majlis rows in each region.
   - A milestone funnel that shows the % reaching each milestone.
   - A CSV export, and a link to member-level detail (the member report).
3. **Program settings** (department head or admin):
   - courses (pick from the department's member-wide courses, then order them)
   - objective
   - milestones (pick a lesson or a chapter)
   - targets grid (quarter × metric)

Visual and component choices follow the existing compliance dashboard and the Brand Center component guidance for the
`admin-portal` target. These are resolved in the plan, not here.

## 10. Build approach

- The design, the plan and every review stay with the coordinator (user rule: Qwen never designs).
- Well-specified functions may be delegated to Qwen agents from the frozen plan, test-first, and reviewed before landing.
  Examples are the grouped completion query, the snapshot writer, the CSV serializer, and the quarter calendar helpers.
- Lookups go through the learnhouse-docs MCP and the codebase-memory MCP (graph rebuilt on this worktree).
- There is one Alembic revision, `mka_20261218_goals` (down: `mka_20261217_mask_audit_amc`), which creates `mka_goal_program`,
  `mka_goal_program_course`, `mka_goal_milestone`, `mka_goal_target` and `mka_goal_snapshot`.
- Tests use synthetic rosters only.

## 11. Out of v1

- **Atfal and other tanzeems.** The roster is Khuddam only.
- **Per-region or per-majlis targets.** National targets only in v1.
- **Time spent, and scores from inline lesson quiz blocks** (not stored by LearnHouse, so they would need an upstream change).
  Graded-assignment scores **are** in v1 (§4a).
- **Score history before go-live** (retries overwrite submissions).
- **Engagement analytics from Tinybird.** At most a link to the native analytics.
- **Reminders or "push the region" actions.** These could reuse the compliance automation later.
- **Historical roster.** Reconstructed quarters use today's roster.
- **Programs that span departments.**

## 12. Decisions (user, 2026-12-17)

- **Q1: add quiz and assignment scores in v1** as a fifth metric (M5, defined in §4a). Scores come from graded assignments only.
- **Q2: regional and majlis viewers are in**, read-only, filtered to their own area.
- **Q3: goals reads fail open** for every tier (totals only).
- **Q4: quarter cutoffs are end of day UTC.**
- **Q5: one-course programs are auto-created** when a course is marked member-wide.
- **Q6: a program belongs to one term**, with "copy to next term" (courses and milestones carried, new targets).
- **R11: the nightly snapshot is for yesterday (UTC)**, so its cutoff is already past. Scores are read at run time and stored only for yesterday; a `?day=` backfill stores none (`scores_recorded=false`).
- **R13: the query count is constant in roster size** (report at most 11, series at most 15), not a fixed 4.
- **R14/R19: a quarter is closed** when the date evaluated is on or after its end and that end day has passed in real time. Reports judge the quarter containing `as_of`; `/departments` adds the last closed quarter's verdict from the snapshot at its end date.

## 13. Open questions (original list, now answered in §12)

- **Q1. "Course goals".** Is progress (the four metrics) enough to "measure success on their courses"? Or do you also want quiz
  or assignment scores (for example "average quiz score ≥ 70 %") as a fifth metric in v1?
- **Q2. Regional and majlis viewers.** Should regional Qaideen and Qaideen see department program reports filtered to their area
  (recommended, so they can see they are behind), or should only department heads and admins see them?
- **Q3. Audit for aggregate reads.** Should all goals reads fail open (recommended, since they return no member rows), or should
  majlis-tier reads fail closed like member reads?
- **Q4. Quarter cutoff timezone.** Should the cutoff be end of day UTC (recommended: simple, and the server clock) or US Eastern?
- **Q5. Who creates programs.** Should one-course programs be auto-created when a course is marked member-wide (recommended), or
  should department heads create every program by hand?
- **Q6. Term boundaries.** Can a program span terms (a two-year book), or is a program always one term, copied to the next term
  with new targets?
