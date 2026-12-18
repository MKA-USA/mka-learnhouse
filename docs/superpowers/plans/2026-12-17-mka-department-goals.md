# MKA Department goals: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a "Department goals" area where a department head, an admin, a regional Qaid or a Qaid reads the program metrics M1-M5
for any quarter end. The metrics are computed against the active roster and shown nationally and by region and majlis, with optional national targets.

**Architecture:** new fork tables (programs, milestones, targets, aggregate snapshots) and a pure metrics engine that makes a
fixed number of grouped SQL queries. A router `/mka/goals` reuses `compliance_scope` and `member_view_audit`. A nightly snapshot
runs through the existing cron workflow. On the web there is a `/dash/goals` page set in `components/mka/goals/`, plus two nav hook lines.

**Tech Stack:** FastAPI + SQLModel + Alembic (uv), Next.js + HeroUI v3 (read `~/.heroui-docs/INDEX.md` before UI work), bun tests.

**Spec:** `docs/superpowers/specs/2026-12-17-mka-department-goals.md`. Read §2-§8 before any task.

## Global Constraints

- **Fork safety.** New code goes only in `apps/api/src/{db,services/mka,routers}/mka_*` / `goals_*`, `apps/web/components/mka/goals/`,
  `apps/web/services/mka/goals.ts` and `apps/web/app/orgs/[orgslug]/dash/goals/`.
  - The only upstream edits allowed are the pure-addition lines in Task 9 (DashLeftMenu, DashMobileMenu) and router mounting in
    `src/router.py` beside the existing `# MKA fork` lines.
  - Each such edit must be logged with its exact diff in `.codebase-memory/upstream-modifications.md`.
- **Migration.** One revision, `mka_20261218_goals` (32 characters or fewer). Its down_revision is `mka_20261217_mask_audit_amc`, and Alembic must have a single head.
- **Data.** Synthetic data only in tests and fixtures, such as `example.invalid` emails and made-up AMC ids.
- **Denominator.** It is `mka_member.active = true` in scope. Unclaimed members count with done=0. Office accounts are never linked, and must not get a fallback.
- **Completion time.** Use the string predicate `TrailStep.creation_date < cutoff`, where `cutoff = "<as_of + 1 day> 00:00:00"` (UTC, decision Q4).
  Count `DISTINCT activity_id` and only `complete = true`. Do not cast to a timestamp.
- **Scores.** Only `AssignmentUserSubmission.submission_status == GRADED` for assignments that are not `ungraded` and have `course_id` in the program.
  The percentage is `grade / Σ max_grade_value * 100`, clamped to 0-100. The pass threshold is `pass_threshold_percentage or 50`. Scores are current-only, and earlier dates come from snapshots or show `None` ("not recorded").
- **Quarters** (MKA term). Q1 is Nov-Jan, Q2 Feb-Apr, Q3 May-Jul, Q4 Aug-Oct. A term string looks like `"2026-27"`.
- **Responses** carry `Cache-Control: private, no-store`. Goals responses never contain member rows, names, AMC ids, emails or user ids.
- **Scope.** Use `resolve_scope` unchanged.
  - A department viewer sees only programs with `department == filter_value` (case-folded `_same`).
  - Region and majlis viewers read every program, restricted to their rows, and cannot write.
  - `own`, `none` and API tokens cannot write. `own` and `none` cannot read.
  - Id-addressed refusals return the same 403 `{"detail": "Not allowed"}` for an unknown, foreign or forbidden id.
- **Audit.** `record_view(db, scope, action="view_goals", row_count=<number of groups>, filters=...)` fails open for every tier (Q3).
  Add `"view_goals"` to the fail-open set in `member_view_audit.py` (a fork file).
- **Query budget.** `report` and `series` make 5 queries or fewer for any roster size. Tests assert this with 10 and 1,000 synthetic members.
- **Build split** (user rule). The coordinator owns design and review. Tasks marked **[Qwen]** may be implemented by a Qwen agent from this plan.
  Every other task goes to a Sonnet executor. All diffs are reviewed before commit. Executors use the learnhouse-docs MCP and the codebase-memory MCP for lookups.
- **Checks.**
  - API tests, from `apps/api`: `LEARNHOUSE_AUTH_JWT_SECRET_KEY=$TEST_JWT uv run --no-sync python -m pytest <path> -q`. `$TEST_JWT` is any throwaway string of 32+ characters (the coordinator puts the value in each executor prompt).
  - Lint: `pipx run ruff==0.15.9 check ./apps/api`.
  - Web: `bun test tests` plus eslint on touched files.
- **Commits.** Commits stay on `feature/mka-department-goals`. Never push or open a PR without the user's OK, and use `-R MKA-USA/mka-learnhouse`.

## Review Focus

1. **A program whose lesson set changes.** If a milestone's anchor lesson is unpublished or deleted, the milestone reports `valid: false`
   and its value is `None`, with no crash and no shift. Test in Task 4.
2. **Duplicate TrailSteps** for the same (user, activity) on Postgres without the unique constraint must not double-count. Test in Task 4.
3. **An empty program** (0 published lessons), an empty roster or an empty scope (a majlis viewer whose majlis has 0 members) gives all
   percentages `None`, not a ZeroDivisionError or 0 %. Test in Task 4.
4. **Snapshots versus reconstruction.** A report for a date that has a snapshot must use the snapshot even after the trail data changes,
   and a milestone created after that date falls back per metric. Test in Task 5.
5. **A department head typing another department's program uuid, or a random uuid,** gets the identical 403 on every
   id-addressed route, including the writes. Test in Task 7.

---

### Task 1: Models and migration

**Files:**
- Create: `apps/api/src/db/mka_goals.py`, `apps/api/migrations/versions/mka_20261218_goals.py`
- Test: `apps/api/src/tests/services/mka/test_goals_models.py`

**Interfaces (Produces):** SQLModel tables:
- `MkaGoalProgram`: id, `program_uuid` (str, unique, `"goalprog_" + uuid4`), org_id (FK org, CASCADE), department (str, not null),
  term (str, e.g. "2026-27"), name, objective (nullable text), auto (bool, True when created by `ensure_default_programs`),
  created_by, updated_by (nullable int), created_at, updated_at (ISO str).
  It has an index on (org_id, department, term).
- `MkaGoalProgramCourse`: id, program_id (FK, CASCADE), course_id (FK course, CASCADE), position (int).
  It is unique on (program_id, course_id).
- `MkaGoalMilestone`: id, program_id (FK, CASCADE), name, anchor_activity_id (FK activity, SET NULL, nullable), created_at.
- `MkaGoalTarget`: id, program_id (FK, CASCADE), quarter (1-4), metric (str: `M1|M2|M3|M4|M5|M5p`),
  milestone_id (nullable FK, CASCADE), assignment_id (nullable FK assignment, CASCADE), target_value (float), updated_by, updated_at.
  It is unique on (program_id, quarter, metric, milestone_id, assignment_id).
- `MkaGoalSnapshot`: id, org_id, program_id (FK, CASCADE), snapshot_date (str `YYYY-MM-DD`), region (str), majlis (str),
  roster, claimed, unconfirmed, not_started, in_progress, completed, lessons_done_sum (int), progress_sum (float),
  lesson_count (int), milestones (JSON `{milestone_id: reached}`), scored_count (int), score_sum (float), passed (JSON `{assignment_id: n}`), created_at.
  It is unique on (program_id, snapshot_date, region, majlis).

- [ ] **Step 1: Write tests.**
  - `test_tables_create_and_cascade`: deleting a program deletes its courses, milestones, targets and snapshots.
  - `test_target_unique`: a duplicate (program, quarter, metric, None, None) raises IntegrityError.
  - `test_single_alembic_head`: follow the existing single-head test pattern in `src/tests` (search "heads"), and assert the head is `mka_20261218_goals`.
- [ ] **Step 2:** Run them and expect FAIL (import error).
- [ ] **Step 3: Implement the models and the migration.**
  - The migration creates the 5 tables with their indexes and constraints. Its downgrade drops them in reverse order.
  - Import the models where the other `mka_*` models are registered for metadata. Search for `mka_member` imports.
- [ ] **Step 4:** Run them and expect PASS. Also run `uv run --no-sync alembic heads`, which must print exactly one head.
- [ ] **Step 5:** Commit: `feat(goals): program, milestone, target and snapshot tables`.

### Task 2: Term calendar helpers **[Qwen]**

**Files:** Create `apps/api/src/services/mka/goals_calendar.py`. Test `apps/api/src/tests/services/mka/test_goals_calendar.py`.

**Interfaces (Produces):**
- `term_of(d: date) -> str`
- `term_bounds(term: str) -> tuple[date, date]` (Nov 1 to Oct 31)
- `quarter_ends(term: str) -> list[date]` (4 dates)
- `quarter_of(d: date) -> tuple[str, int]`
- `cutoff(as_of: date) -> str` (`"YYYY-MM-DD 00:00:00"` of the next day)
- `next_term(term: str) -> str`
- `parse_term(s: str) -> str`, which raises `ValueError` on a bad format

- [ ] **Step 1: Write tests.** Assert each of these:
  - `term_of(date(2026,11,1)) == "2026-27"`
  - `term_of(date(2027,10,31)) == "2026-27"`
  - `term_of(date(2027,1,15)) == "2026-27"`
  - `quarter_ends("2026-27") == [date(2027,1,31), date(2027,4,30), date(2027,7,31), date(2027,10,31)]`
  - `quarter_of(date(2027,2,1)) == ("2026-27", 2)`
  - `cutoff(date(2027,1,31)) == "2027-02-01 00:00:00"`
  - `next_term("2099-00") == "2100-01"`
  - `parse_term("2026-28")` raises (the years must be consecutive)
  - `"2027-01-31 23:59:59.999999" < cutoff(date(2027,1,31))` and `"2027-01-31 23:59:59" < cutoff(date(2027,1,31))`, so string ordering holds
- [ ] **Step 2:** Run and expect FAIL. **Step 3:** Implement with no DB dependency. **Step 4:** Run and expect PASS.
- [ ] **Step 5:** Commit: `feat(goals): MKA term calendar helpers`.

### Task 3: Program service

**Files:** Create `apps/api/src/services/mka/goals_programs.py`. Test `apps/api/src/tests/services/mka/test_goals_programs.py`.

**Interfaces:**
- **Consumes:**
  - Task 1 models
  - Task 2 `term_of`, `next_term` and `parse_term`
  - `trail_counts.course_activities`: read its real signature first, and if it takes several courses, use that
  - `compliance_scope.Scope` and `_same`
- **Produces:**
  - `can_read(scope, program) -> bool`. True for `all`, for a matching department, and for region or majlis viewers.
  - `can_write(scope, department: str) -> bool`. True for `all` with source other than `token`, and for a department viewer of that department.
  - `async ensure_default_programs(db, org_id: int, today: date) -> int`. For every `MkaMemberCourse` with a department and no program in
    `term_of(today)` that contains it, create an `auto=True` program named after the course with that one course. It returns the number created and is idempotent.
    It links by `course_id`, never by `MkaMemberCourse.id`, because the member-courses PUT deletes and re-creates those rows.
  - `async list_programs(db, scope, department: str | None, term: str) -> list[MkaGoalProgram]`
  - `async get_program(db, scope, program_uuid) -> MkaGoalProgram`. It raises `HTTPException(403, "Not allowed")` for unknown or forbidden uuids.
  - `async create_program(db, scope, *, department, term, name, objective, course_ids: list[int]) -> MkaGoalProgram`
  - `async update_program(db, scope, program, *, name=None, objective=None, course_ids=None) -> MkaGoalProgram`
  - `async delete_program(db, scope, program) -> None`
  - `async copy_to_next_term(db, scope, program) -> MkaGoalProgram`. It copies courses and milestones but not targets. If the next term
    already has a program with the same name, it returns 409.
  - `async program_lessons(db, program) -> list[dict]`. The result is `[{activity_id, activity_uuid, name, chapter_name, course_id, index}]`,
    with courses in `position` order and `index` starting at 0 across the whole program.
  - `milestone_prefix(lessons, milestone) -> list[int] | None`. It returns the activity_ids with index ≤ the anchor's index, or None when the anchor is missing.
  - Milestone CRUD: `async add_milestone(db, scope, program, *, name, anchor_activity_id)`, `rename_milestone`, `delete_milestone`.
    The anchor must be in `program_lessons`, or the call returns 422.
- **Validation** (422 for each):
  - every course_id must be a member-wide course (`MkaMemberCourse`) in the org whose department matches the program's
  - course_ids must not be empty
  - department must not be empty
  - a term that is malformed according to `parse_term`

- [ ] **Step 1: Write tests,** using `add_course` (from `src.tests.routers.mka_compliance_world`) and the `add_members`/`member_values`
  helpers in `src.tests.services.mka.test_member_reports`:
  - `test_ensure_default_programs_idempotent`: two member-wide courses give 2 programs, and a second call returns 0.
  - `test_program_lessons_order_across_courses`: two courses of 2 lessons give indices 0-3, in course position order then chapter and activity order.
  - `test_milestone_prefix_and_invalid_anchor`: unpublishing the anchor activity makes `milestone_prefix` return None.
  - `test_dept_viewer_cannot_read_other_department` and `test_unknown_uuid_same_403`: both give 403 with detail "Not allowed".
  - `test_region_viewer_reads_but_cannot_write`
  - `test_token_scope_cannot_write`
  - `test_create_rejects_course_of_other_department` (422)
  - `test_copy_to_next_term_copies_milestones_not_targets`
- [ ] **Step 2:** Run and expect FAIL. **Step 3:** Implement. **Step 4:** Run and expect PASS.
- [ ] **Step 5:** Commit: `feat(goals): programs, milestones and default programs`.

### Task 4: Metrics engine (reconstruction plus current scores) **[Qwen for the two query builders; coordinator reviews the SQL]**

**Files:** Create `apps/api/src/services/mka/goals_metrics.py`. Test `apps/api/src/tests/services/mka/test_goals_metrics.py`.

**Interfaces:**
- **Consumes:** Task 3 `program_lessons` and `milestone_prefix`, `member_reports._scope_clauses(scope)`, and Task 2 `cutoff`.
- **Produces:**
  - `Cell` (dataclass): region, majlis, roster, claimed, unconfirmed, not_started, in_progress, completed, lessons_done_sum,
    progress_sum, lesson_count, milestones: dict[int, int], scored_count, score_sum, passed: dict[int, int].
  - `async reconstruct(db, scope, program, cutoffs: list[str], *, with_scores: bool) -> dict[str, list[Cell]]`. It returns one list of
    per-(region, majlis) cells per cutoff, in a fixed number of queries:
    1. the roster query (`active`, scope clauses), giving member_id, user_id, link_status, region, majlis
    2. `program_lessons` (constant cost)
    3. **the completion query:** `SELECT user_id, COUNT(DISTINCT CASE WHEN creation_date < c THEN activity_id END)` per cutoff,
       plus `COUNT(DISTINCT CASE WHEN activity_id IN prefix_k AND creation_date < c THEN activity_id END)` per (milestone, cutoff),
       `FROM trailstep WHERE complete AND user_id IN (linked) AND activity_id IN (L) GROUP BY user_id`.
       Use `CASE` (portable to sqlite). The milestone and cutoff products are capped at 10 milestones × 5 cutoffs, and anything more returns 422.
    4. **the score query** (only when `with_scores`; current values only): the per-user mean % across GRADED submissions in A, plus
       per-assignment pass flags. It joins a per-assignment `SUM(max_grade_value)` subquery.
  - `summarize(cells: list[Cell], milestone_ids: list[int], assessment_ids: list[int]) -> dict`. It returns this shape (used by Tasks 5-7):
    `{"roster","claimed","not_claimed","unconfirmed","not_started","in_progress","completed","lesson_count",
      "m1": {mid: pct|None}, "m2": pct|None, "m3": int, "m4": pct|None, "avg_progress_claimed": pct|None,
      "m5": pct|None, "m5_coverage": {"scored": n, "roster": n}, "m5p": {aid: pct|None}}`
    A pct is rounded to 1 decimal and is None when its denominator is 0. M4 is `progress_sum/roster*100`. M5 is `score_sum/scored_count`.
  - `group(cells, by: Literal["national","region","majlis"]) -> list[dict]`. Each entry is `summarize` output plus `region` and/or `majlis`, sorted by region then majlis.

The metric definitions are exactly spec §4 and §4a. A member's state at a cutoff is:
- `not_claimed` (user_id None)
- `completed` (done == |L| > 0)
- `in_progress` (done > 0)
- `not_started` otherwise

`unconfirmed` counts `link_status == "provisional"`.

- [ ] **Step 1: Write tests,** each with hand-checkable synthetic data:
  - `test_four_metrics_by_hand`: 4 members, where 1 is unclaimed, 1 has done 0/4, 1 has done 2/4 (milestone through lesson 2) and 1 has done 4/4.
    The expected values are m1 = 50.0, m2 = 25.0, m3 = 6, m4 = 37.5 and avg_progress_claimed = 50.0.
  - `test_cutoff_excludes_later_steps`: the same member gives 2 lessons at Q1 and 4 at Q2, using `creation_date` strings on both sides of the cutoff.
  - `test_duplicate_steps_counted_once`: insert two TrailSteps for the same (user, activity). (If a unique constraint blocks the insert in sqlite,
    run this one against `MKA_TEST_POSTGRES_URL` and skip it otherwise, using the existing PG-gated pattern.)
  - `test_incomplete_step_ignored`: `complete=False` does not count.
  - `test_empty_program_and_empty_scope_give_none`
  - `test_invalid_milestone_reports_none`
  - `test_scores_graded_only_and_coverage`: GRADED 80 % and 60 %, one SUBMITTED, and one ungraded assignment ignored.
    The expected values are m5 = 70.0 and coverage 2/4. m5p for an assignment with threshold 70, where only the 80 % member passed, is 25.0.
  - `test_scope_majlis_viewer_sees_only_own_cells`
  - `test_query_budget_constant`: count statements with a SQLAlchemy `before_cursor_execute` listener. The count is the same for 10 and 1,000 members and is ≤ 5.
- [ ] **Step 2:** Run and expect FAIL. **Step 3:** Implement. **Step 4:** Run and expect PASS.
- [ ] **Step 5:** Commit: `feat(goals): bounded metrics engine with as-of reconstruction and scores`.

### Task 5: Snapshots (writer, reader merge, cron endpoint) **[Qwen for the writer]**

**Files:**
- Create `apps/api/src/services/mka/goals_snapshots.py` and `apps/api/src/routers/mka_goal_snapshots.py`.
- Modify `apps/api/src/routers/mka_automation.py` (fork file): include the router as `mka_member_retention` does.
- Modify `.github/workflows/mka-automation-cron.yaml` (fork file): add a step after member-retention that posts
  `$BASE_URL/goal-snapshots/run?dry_run=$DRY_RUN` with the same error handling.
- Test `apps/api/src/tests/services/mka/test_goals_snapshots.py` and `apps/api/src/tests/routers/test_mka_goal_snapshots_router.py`.

**Interfaces:**
- **Consumes:** Task 4 `reconstruct` and `Cell`, plus Task 3 `ensure_default_programs`.
- **Produces:**
  - `async write_snapshots(db, org_id: int, day: date, *, dry_run: bool) -> dict`. It returns `{"programs": n, "rows": n, "dry_run": bool}`.
    It first calls `ensure_default_programs`, then for every program of `term_of(day)` takes an all-scope reconstruct at `cutoff(day)` with scores.
    It deletes and re-inserts that (program, day) in one transaction, so it is idempotent.
  - `async cells_at(db, scope, program, day: date, milestone_ids, assessment_ids) -> tuple[list[Cell], dict[str, str]] | None`.
    It returns None when there is no snapshot. Otherwise it returns the cells filtered by the scope's region or majlis, plus a per-metric `source` map.
    Milestone ids missing from the snapshot JSON are marked `"reconstructed"`, and the caller fills them in.
  - `POST /goal-snapshots/run?dry_run=bool`, behind `Depends(require_cron_secret)`. It picks orgs the same way member-retention does, so read that first.
- [ ] **Step 1: Write tests:**
  - `test_write_is_idempotent`: two runs on the same day give the same row count.
  - `test_snapshot_wins_over_changed_trail`: take a snapshot, then delete a TrailStep. `cells_at` still returns the old count.
  - `test_new_milestone_falls_back`
  - `test_dry_run_writes_nothing`
  - Router tests: no secret gives 401, and a good secret gives 200 with counts. Copy `test_mka_member_retention_router.py`'s setup.
- [ ] **Step 2:** Run and expect FAIL. **Step 3:** Implement. **Step 4:** Run and expect PASS. Then run `actionlint` on the workflow if it is available.
- [ ] **Step 5:** Commit: `feat(goals): nightly aggregate snapshots`.

### Task 6: Targets and status

**Files:** Create `apps/api/src/services/mka/goals_targets.py`. Test `apps/api/src/tests/services/mka/test_goals_targets.py`.

**Interfaces (Produces):**
- `async get_targets(db, program) -> list[MkaGoalTarget]`
- `async put_targets(db, scope, program, items: list[TargetIn]) -> list[MkaGoalTarget]`. This replaces the full set.
  - `TargetIn` is a pydantic model with fields quarter, metric, milestone_id, assignment_id and value.
  - Validation: M1 needs a milestone of this program, M5p needs an assessment in A, and the others need neither. A percentage
    metric's value must be 0-100, and M3's must be ≥ 0. Anything else is 422.
  - It sets updated_by.
- `status(target_value, actual, *, quarter_end: date, today: date, term_start: date) -> dict`. It returns
  `{"target", "actual", "gap", "state": "on_track"|"behind"|"pace_ahead"|"pace_behind"|"no_data"}`.
  - When `today > quarter_end`, it compares the actual to the target.
  - Otherwise the pace is `target * (today - term_start).days / (quarter_end - term_start).days`, and the state is pace_ahead when actual ≥ pace, else pace_behind.
  - If `actual is None`, the state is no_data.
- [ ] **Step 1: Write tests:**
  - `test_status_after_quarter_end_behind`
  - `test_status_pace_mid_quarter`: with term_start 2026-11-01, quarter_end 2027-01-31 and target 40, today 2026-12-16 is 45 of 91 days, so
    `round(pace, 1) == 19.8`. An actual of 25 gives pace_ahead, and 15 gives pace_behind.
  - `test_put_rejects_m1_without_milestone`
  - `test_dept_head_other_department_403`
  - `test_put_replaces_set`
- [ ] **Steps 2-4:** Run and expect FAIL, implement, then run and expect PASS. **Step 5:** Commit: `feat(goals): targets and on-track status`.

### Task 7: Router `/mka/goals`

**Files:**
- Create `apps/api/src/routers/mka_goals.py`.
- Modify `apps/api/src/router.py`: add an import and an include beside `mka_members_router_module`, each with `# MKA fork`, and log them in upstream-modifications.
- Modify `apps/api/src/services/mka/member_view_audit.py` to make `view_goals` fail open.
- Modify `apps/api/src/routers/mka_members.py`: after the member-courses PUT commits, call `ensure_default_programs(db, org_id, date.today())` (Q5).
- Test `apps/api/src/tests/routers/test_mka_goals_router.py`.

**Interfaces:** endpoints exactly as spec §7, with these response shapes:
- `GET /departments` returns `[{department, programs: [{program_uuid, name, term, objective, headline: {m2, m4, roster}, current_targets: [...status]}]}]`
  - It calls `ensure_default_programs` first.
  - The headline uses today's reconstruct, with no scores, batched over all of the viewer's current-term programs (one roster query, one lesson query, one completion query).
- `GET /programs/{uuid}` returns the program, courses, milestones (with `valid`), assessments and `can_write: bool`.
- `GET /programs/{uuid}/report?as_of=YYYY-MM-DD&group=...` returns `{program, as_of, sources: {metric: "snapshot"|"reconstructed"|"not_recorded"}, caveats: [str], national: summary, groups: [...], lessons_total, milestones: [{id,name,valid}], assessments: [{id,name,pass_threshold}], targets: [status...]}`
  - `as_of` defaults to today and must not be a future date (422).
  - M5 for a past date without a snapshot is `None`, with source `not_recorded`.
- `GET /programs/{uuid}/series?term=` returns `{points: [{label: "Q1"|..|"Today", as_of, national: summary, by_region: [...]}]}`. Only quarter ends ≤ today are included.
- `GET /programs/{uuid}/report.csv?as_of&group=` returns a `text/csv` body. Columns: region, majlis, roster, claimed, not_claimed, m1_<milestone name>…, m2, m3, m4, m5, m5_scored.
- Write routes use `can_write`, and refusals use the shared 403.

- [ ] **Step 1: Write tests** (copy the `call`/`fake_scopes` helpers from `test_mka_members_report_router.py`):
  - The tier matrix:
    - a department head reads their own department (200)
    - a department head reads another department's program (403, "Not allowed")
    - an unknown uuid (identical 403)
    - a region viewer gets only their region's groups and a write is 403
    - a majlis viewer gets only their majlis
    - a token reads (200) but writes (403)
    - `own` gets 403
  - `test_no_member_identity_in_any_goals_response`: no `first_name`, `amc_id`, `email`, `user_id` or `last_name` appears in the text
    of the report, series, departments or CSV responses.
  - `test_audit_row_written_and_fail_open`: patch `record_view` so the write fails. The report must still return 200 for the majlis tier.
  - `test_future_as_of_422`
  - `test_past_scores_not_recorded_without_snapshot`
  - `test_member_courses_put_creates_default_programs`
  - `test_cache_control_private_no_store`
- [ ] **Steps 2-4:** Run and expect FAIL, implement, then run and expect PASS. Then run the full `src/tests` suite and ruff.
- [ ] **Step 5:** Commit: `feat(goals): /mka/goals API with scope tiers and audit`.

### Task 8: Web data layer and formatting **[Qwen for the pure formatters]**

**Files:**
- Create `apps/web/services/mka/goals.ts`, following `services/mka/compliance.ts`'s fetch, auth and SWR pattern, and `apps/web/components/mka/goals/format.ts`.
- Test `apps/web/tests/mka-goals-format.test.mjs`.

**Interfaces (Produces):**
- Typed fetchers: `getGoalDepartments`, `getProgram`, `getProgramReport(uuid, {asOf, group})`, `getProgramSeries(uuid, term)`,
  `getTargets`, `putTargets`, `createProgram`, `updateProgram`, `deleteProgram`, `copyProgram`, `addMilestone`, `deleteMilestone`, and `programCsvUrl`.
  The TS types mirror Task 7's shapes.
- Formatters:
  - `fmtPct(v: number|null) => "—"|"37.5%"`
  - `fmtCount`
  - `statusLabel(state) =>` "On track" | "Behind target" | "Ahead of pace" | "Behind pace" | "No data"
  - `sourceLabel(s) =>` "Recorded" | "Rebuilt from history" | "Not recorded"
  - `quarterOptions(term, today) => [{label:"Q1 (ends 31 Jan 2027)", asOf:"2027-01-31", disabled:boolean}, ..., {label:"Today", asOf}]`
  - `coverageText(scored, roster) => "Based on 40 of 4,500 members"`
- [ ] **Step 1: Write tests** for each formatter's exact strings, including null and zero inputs and that future quarters are disabled.
- [ ] **Steps 2-4:** Run `bun test tests/mka-goals-format.test.mjs`: FAIL, then implement, then PASS. **Step 5:** Commit: `feat(goals): web data layer and formatters`.

### Task 9: Pages, components and nav hooks

**Files:**
- Create `apps/web/app/orgs/[orgslug]/dash/goals/page.tsx` (department home), `.../dash/goals/[programuuid]/page.tsx` (report)
  and `.../dash/goals/[programuuid]/settings/page.tsx`.
- Create in `apps/web/components/mka/goals/`: `DepartmentHome.tsx`, `ProgramCard.tsx`, `ProgramReport.tsx`, `MetricTile.tsx`,
  `SeriesChart.tsx`, `RegionTable.tsx`, `MilestoneFunnel.tsx`, `AssessmentTable.tsx`, `ProgramSettings.tsx` and `TargetsGrid.tsx`.
- Modify (pure additions, each line marked `{/* MKA fork */}` or `// MKA fork`) `apps/web/components/Dashboard/Menus/DashLeftMenu.tsx` and
  `DashMobileMenu.tsx`: add a "Department goals" link to `/dash/goals` right after the Compliance link, gated on the same
  `mkaScope !== 'none'`, using an icon from the same icon set.
- Log both edits with their exact diff in `.codebase-memory/upstream-modifications.md` as the next H number.
- Add `tests/mka-goals-hooks.test.mjs`, which asserts both hook lines exist.

**Requirements:**
- **Before building the UI:**
  - read `~/.heroui-docs/INDEX.md` and the relevant component docs
  - call `mcp__mka-brandcenter__get_component_guidance` (brand `mka-usa`, target `admin-portal`) for tables, stat tiles and charts
  - reuse the compliance dashboard's layout and chart choice (look in `components/mka/compliance/`)
- Copy rules:
  - Department names come from Brand Center canonical spellings via a display map of slug to name (e.g. `taleem` to "Taleem").
  - Never use "overdue" or "non-compliant".
  - "Not claimed" means a roster member with no account yet.
  - The source badge and caveats come from the API `caveats`.
  - When a program has 0 graded assessments, settings shows: "Scores appear only for graded assignments (auto-graded quizzes). Quiz blocks inside lessons are not scored."
- The report page has:
  - an as-of select from `quarterOptions` plus a date input (max today)
  - group tabs for National, Regions and Majalis
  - metric tiles with target status and coverage text on M5
  - the series chart
  - the region table with expandable majlis rows
  - the milestone funnel and the assessment table
  - a "Download CSV" button
  - for each course, a link to the existing member report for member detail. Find that route by searching `report?` in `apps/web/services/mka`.
- Settings and the edit buttons are shown only when `can_write` is true.
- [ ] **Step 1:** Write the hook-guard test so it fails. **Step 2:** Run and expect FAIL.
- [ ] **Step 3:** Build the pages. Run eslint on the touched files and `bun run build`, which must compile.
- [ ] **Step 4:** Run `bun test tests` and expect PASS. Run the app locally against a synthetic seeded DB, check each page renders for an admin and for a
  department-head scope, and take screenshots.
- [ ] **Step 5:** Commit: `feat(goals): Department goals dashboard pages`.

### Task 10: Docs and final verification (coordinator)

- [ ] Runbook `docs/runbooks/mka-department-goals.md` covering:
  - what each metric means
  - "graded assignments only" for scores
  - how snapshots run (the cron, dry-run variable)
  - how a department head sets targets
- [ ] Full API suite, ruff, `bun test tests`, and eslint all green. Then an independent review (an Opus reviewer that did not author the change).
- [ ] Ask the user before pushing or opening a PR. After the merge, check `GET https://ilm-dev.mkausa.org/api/v1/mka/health/schema`,
  which must return `ok: true` and `alembic_at_head: true`, then smoke-test `/dash/goals` with a department-head account.
