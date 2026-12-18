"""MKA fork: /mka/goals router (department goals, Task 7). Synthetic data only (example.invalid emails)."""

from datetime import date, datetime
from unittest.mock import patch

import pytest
from sqlalchemy import event, insert, select

from src.db.mka_goals import MkaGoalProgram
from src.db.mka_member import MkaMemberCourse, MkaMemberViewAudit
from src.db.organization_config import OrganizationConfig
from src.services.mka import member_view_audit as audit_mod
from src.services.mka.compliance_scope import Scope, resolve_scope as real_resolve_scope
from src.services.mka.goals_programs import add_milestone, create_program
from src.services.mka.goals_snapshots import write_snapshots
from src.tests.routers.mka_compliance_world import add_course, add_user
from src.tests.routers.test_mka_members_import_router import session_client
from src.tests.services.mka.test_goals_metrics import _add_members, _add_step, _member, _setup_program

SCOPE_PATCH = "src.routers.mka_goals.resolve_scope"
TODAY_PATCH = "src.routers.mka_goals._today"
BASE = "/api/v1/mka/goals"
TODAY = date(2027, 2, 10)  # term 2026-27, Q2; Q1 ended 2027-01-31
PII_WORDS = ("first_name", "last_name", "amc_id", "email", "user_id", "example.invalid")
NOT_ALLOWED = {"detail": "Not allowed"}


@pytest.fixture(autouse=True)
async def _setup(db, org, admin_user, regular_user):
    db.add(OrganizationConfig(org_id=org.id, config={"config_version": "2.0"},
                              creation_date=str(datetime.now()), update_date=str(datetime.now())))
    await db.commit()


def ALL(org, uid=1):  # noqa: N802
    return Scope("all", org.id, "admin_role", uid)


def DEPT(org, dept, uid=2):  # noqa: N802
    return Scope("filtered", org.id, "attribute_filter", uid, filter_field="department", filter_value=dept)


def REGION(org, value, uid=2):  # noqa: N802
    return Scope("filtered", org.id, "attribute_filter", uid, filter_field="region", filter_value=value)


def MAJLIS(org, value, uid=2):  # noqa: N802
    return Scope("filtered", org.id, "attribute_filter", uid, filter_field="majlis", filter_value=value)


def fake_scopes(by_user: dict):
    async def fake(request, user, org_id, org_slug, db):
        return by_user[user.id] if user.id in by_user else await real_resolve_scope(request, user, org_id, org_slug, db)
    return fake


async def call(db, uid, method, path, scopes=None, today=TODAY, **kw):
    with patch(SCOPE_PATCH, side_effect=fake_scopes(scopes or {})), patch(TODAY_PATCH, return_value=today):
        async with session_client(db, uid) as c:
            return await getattr(c, method)(f"{BASE}{path}", **kw)


async def world(db, org, *, with_extra_majlis=None):
    """Course 1 (4 lessons 101-104), program Tarbiyyat; Gulf/Dallas: unclaimed, 0/4, 2/4, 4/4; Northeast/Boston: 1/4."""
    ids, program = await _setup_program(db, org)
    for uid in (11, 12, 13, 14):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    rows = [
        _member(org.id, 1), _member(org.id, 2, user_id=11), _member(org.id, 3, user_id=12),
        _member(org.id, 4, user_id=13), _member(org.id, 5, majlis="Boston", region="Northeast", user_id=14),
    ]
    if with_extra_majlis:
        rows.append(_member(org.id, 6, majlis=with_extra_majlis))
    await _add_members(db, rows)
    for aid in (101, 102):
        await _add_step(db, org.id, 12, 1, aid, "2027-01-15")
    for aid in (101, 102, 103, 104):
        await _add_step(db, org.id, 13, 1, aid, "2027-01-15")
    await _add_step(db, org.id, 14, 1, 101, "2027-02-05")
    return ids, program


def report(org, program, extra=""):
    return f"/programs/{program.program_uuid}/report?org_slug={org.slug}{extra}"


# --- tiers ---------------------------------------------------------------------------------------------------------


async def test_admin_report_today_with_scores_and_sources(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", report(org, program, "&group=region"), {admin_user.id: ALL(org)})
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    body = r.json()
    assert body["as_of"] == "2027-02-10" and body["program"]["program_uuid"] == program.program_uuid
    nat = body["national"]
    assert (nat["roster"], nat["claimed"], nat["not_claimed"], nat["completed"]) == (5, 4, 1, 1)
    assert nat["m2"] == 20.0 and nat["m3"] == 2 + 4 + 1
    assert [g["region"] for g in body["groups"]] == ["Gulf", "Northeast"]
    assert body["sources"]["m2"] == "reconstructed" and body["sources"]["m5"] == "reconstructed"
    assert body["lessons_total"] == 4 and body["milestones"] == [] and body["assessments"] == []


async def test_department_head_reads_own_department_only(db, org, regular_user):
    _ids, program = await world(db, org)
    other = await _other_dept_program(db, org)
    scopes = {regular_user.id: DEPT(org, "tarbiyyat")}
    assert (await call(db, regular_user.id, "get", report(org, program), scopes)).status_code == 200
    refused = await call(db, regular_user.id, "get", report(org, other), scopes)
    assert refused.status_code == 403 and refused.json() == NOT_ALLOWED
    unknown = await call(db, regular_user.id, "get", f"/programs/goalprog_nope/report?org_slug={org.slug}", scopes)
    assert unknown.status_code == 403 and unknown.json() == NOT_ALLOWED and unknown.text == refused.text


async def _other_dept_program(db, org):
    await add_course(db, org.id, 2, "course_gm2", "Course 2", 2, base=200)
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": 2, "department": "Maal"}])
    await db.commit()
    return await create_program(db, ALL(org), department="Maal", term="2026-27", name="Maal prog", objective=None, course_ids=[2])


async def test_region_viewer_gets_only_their_region_and_cannot_write(db, org, regular_user):
    _ids, program = await world(db, org)
    scopes = {regular_user.id: REGION(org, "northeast")}
    r = await call(db, regular_user.id, "get", report(org, program, "&group=majlis"), scopes)
    assert r.status_code == 200
    body = r.json()
    assert [(g["region"], g["majlis"]) for g in body["groups"]] == [("Northeast", "Boston")] and body["national"]["roster"] == 1
    for method, path, kw in (
        ("patch", f"/programs/{program.program_uuid}?org_slug={org.slug}", {"json": {"name": "x"}}),
        ("delete", f"/programs/{program.program_uuid}?org_slug={org.slug}", {}),
        ("put", f"/programs/{program.program_uuid}/targets?org_slug={org.slug}", {"json": []}),
    ):
        w = await call(db, regular_user.id, method, path, scopes, **kw)
        assert w.status_code == 403 and w.json() == NOT_ALLOWED
    detail = await call(db, regular_user.id, "get", f"/programs/{program.program_uuid}?org_slug={org.slug}", scopes)
    assert detail.json()["can_write"] is False


async def test_majlis_viewer_gets_only_their_majlis(db, org, regular_user):
    _ids, program = await world(db, org)
    r = await call(db, regular_user.id, "get", report(org, program, "&group=majlis"), {regular_user.id: MAJLIS(org, "Dallas")})
    assert [g["majlis"] for g in r.json()["groups"]] == ["Dallas"] and r.json()["national"]["roster"] == 4


async def test_token_can_neither_read_nor_write(db, org, admin_user):
    """m8: org API tokens lost the national tier; goals need a signed-in national user."""
    _ids, program = await world(db, org)
    scopes = {admin_user.id: Scope("all", org.id, "token", None)}
    r = await call(db, admin_user.id, "get", report(org, program), scopes)
    assert r.status_code == 403 and r.json() == NOT_ALLOWED
    w = await call(db, admin_user.id, "patch", f"/programs/{program.program_uuid}?org_slug={org.slug}", scopes, json={"name": "x"})
    assert w.status_code == 403 and w.json() == NOT_ALLOWED


async def test_own_scope_is_refused(db, org, regular_user):
    _ids, program = await world(db, org)
    scopes = {regular_user.id: Scope("own", org.id, "author", regular_user.id, own_course_ids=frozenset({1}))}
    for path in (report(org, program), f"/programs/{program.program_uuid}?org_slug={org.slug}",
                 f"/programs/{program.program_uuid}/series?org_slug={org.slug}",
                 f"/programs/{program.program_uuid}/report.csv?org_slug={org.slug}"):
        r = await call(db, regular_user.id, "get", path, scopes)
        assert r.status_code == 403 and r.json() == NOT_ALLOWED


# --- PII, audit, cache ---------------------------------------------------------------------------------------------


async def test_no_member_identity_in_any_goals_response(db, org, admin_user):
    _ids, program = await world(db, org)
    await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=102)
    await write_snapshots(db, org.id, date(2027, 2, 9), dry_run=False)
    scopes = {admin_user.id: ALL(org)}
    uuid = program.program_uuid
    for path in (report(org, program, "&group=majlis"), report(org, program, "&group=majlis&as_of=2027-02-09"),
                 f"/programs/{uuid}/series?org_slug={org.slug}", f"/programs/{uuid}/report.csv?org_slug={org.slug}&group=majlis",
                 f"/departments?org_slug={org.slug}", f"/programs/{uuid}?org_slug={org.slug}",
                 f"/programs/{uuid}/targets?org_slug={org.slug}"):
        r = await call(db, admin_user.id, "get", path, scopes)
        assert r.status_code == 200, path
        assert not any(w in r.text.lower() for w in PII_WORDS), path


async def test_audit_row_written_and_fail_open(db, org, admin_user, regular_user):
    _ids, program = await world(db, org)
    scopes = {regular_user.id: MAJLIS(org, "Dallas"), admin_user.id: ALL(org)}
    uuid, slug = program.program_uuid, org.slug  # the failing audit rolls the shared test session back and expires ORM objects
    ok = await call(db, regular_user.id, "get", f"/programs/{uuid}/report?org_slug={slug}&group=majlis", scopes)
    assert ok.status_code == 200
    row = (await db.execute(select(MkaMemberViewAudit).where(MkaMemberViewAudit.action == "view_goals"))).scalars().one()
    assert (row.tier, row.row_count, row.actor_user_id, row.org_id) == ("majlis", 1, regular_user.id, org.id)
    assert uuid in (row.filters or "")

    def boom(*a, **k):
        raise RuntimeError("audit down")

    with patch.object(audit_mod, "MkaMemberViewAudit", boom):
        failed = await call(db, regular_user.id, "get", f"/programs/{uuid}/report?org_slug={slug}&group=majlis", scopes)
        assert failed.status_code == 200 and failed.json()["national"]["roster"] == 4
        series = await call(db, regular_user.id, "get", f"/programs/{uuid}/series?org_slug={slug}", scopes)
        csv = await call(db, regular_user.id, "get", f"/programs/{uuid}/report.csv?org_slug={slug}", scopes)
        assert series.status_code == 200 and csv.status_code == 200


async def test_other_actions_still_fail_closed_for_majlis():
    scope = Scope("filtered", 1, "attribute_filter", 2, filter_field="majlis", filter_value="Dallas")

    class Boom:
        def add(self, *_):
            raise RuntimeError("down")

        async def rollback(self):
            return None

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        await audit_mod.record_view(Boom(), scope, action="view_report", row_count=1)  # type: ignore[arg-type]
    assert exc.value.status_code == 503
    await audit_mod.record_view(Boom(), scope, action="view_goals", row_count=1)  # type: ignore[arg-type]


async def test_cache_control_private_no_store(db, org, admin_user):
    _ids, program = await world(db, org)
    scopes = {admin_user.id: ALL(org)}
    uuid = program.program_uuid
    for path in (report(org, program), f"/programs/{uuid}/series?org_slug={org.slug}", f"/departments?org_slug={org.slug}",
                 f"/programs/{uuid}?org_slug={org.slug}", f"/programs/{uuid}/targets?org_slug={org.slug}"):
        assert (await call(db, admin_user.id, "get", path, scopes)).headers["cache-control"] == "private, no-store", path
    csv = await call(db, admin_user.id, "get", f"/programs/{uuid}/report.csv?org_slug={org.slug}", scopes)
    assert csv.headers["cache-control"] == "private, no-store" and csv.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv.headers["content-disposition"]


# --- as_of / history -----------------------------------------------------------------------------------------------


async def test_future_as_of_422(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-02-11"), {admin_user.id: ALL(org)})
    assert r.status_code == 422
    ok = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-02-10"), {admin_user.id: ALL(org)})
    assert ok.status_code == 200


async def test_past_scores_not_recorded_without_snapshot(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), {admin_user.id: ALL(org)})
    body = r.json()
    assert r.status_code == 200 and body["national"]["m5"] is None
    assert body["sources"]["m5"] == "not_recorded" and body["sources"]["m5p"] == "not_recorded"
    assert body["sources"]["m2"] == "reconstructed"
    assert any("history" in c.lower() or "reconstruct" in c.lower() for c in body["caveats"])
    assert body["national"]["completed"] == 1 and body["national"]["m3"] == 2 + 4  # the Feb 5 step is after Jan 31


async def test_snapshot_used_and_new_milestone_reconstructed(db, org, admin_user):
    ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 1, 31), dry_run=False)
    milestone = await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=102)  # created after the snapshot
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), {admin_user.id: ALL(org)})
    body = r.json()
    assert body["sources"]["m2"] == "snapshot" and body["sources"][f"m1:{milestone.id}"] == "reconstructed"
    assert body["national"]["m1"][str(milestone.id)] == 40.0  # users 12 and 13 (2 of 5) reached lesson 102 by Jan 31
    assert body["milestones"] == [{"id": milestone.id, "name": "Half", "valid": True}]


async def test_graded_assessment_listed_with_threshold(db, org, admin_user):
    from src.db.courses.assignments import Assignment, GradingTypeEnum
    _ids, program = await world(db, org)
    db.add(Assignment(id=1, assignment_uuid="a1", org_id=org.id, course_id=1, chapter_id=1, activity_id=101, title="Final",
                      description="d", grading_type=GradingTypeEnum.PERCENTAGE, pass_threshold_percentage=70))
    await db.commit()
    r = await call(db, admin_user.id, "get", report(org, program), {admin_user.id: ALL(org)})
    assert r.json()["assessments"] == [{"id": 1, "name": "Final", "pass_threshold": 70}]


# --- departments ---------------------------------------------------------------------------------------------------


async def test_departments_never_creates_programs_and_flags_pending_snapshot(db, org, admin_user):
    _ids, program = await world(db, org)
    await add_course(db, org.id, 3, "course_gm3", "Course 3", 1, base=300)
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": 3, "department": "Tarbiyyat"}])
    await db.commit()
    before = len((await db.execute(select(MkaGoalProgram))).scalars().all())
    r = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    assert r.status_code == 200
    assert len((await db.execute(select(MkaGoalProgram))).scalars().all()) == before
    [dept] = [d for d in r.json() if d["programs"]]
    assert dept["department"] == "Tarbiyyat" and len(dept["programs"]) == 1
    assert isinstance(dept["department_name"], str) and dept["department_name"]
    p = dept["programs"][0]
    assert p["headline"] is None and p["first_snapshot_pending"] is True and p["program_uuid"] == program.program_uuid


async def test_departments_headline_comes_from_latest_snapshot_and_respects_scope(db, org, admin_user, regular_user):
    _ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 2, 8), dry_run=False)
    await write_snapshots(db, org.id, date(2027, 2, 9), dry_run=False)
    r = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    p = next(d for d in r.json() if d["programs"])["programs"][0]
    assert p["headline"] == {"m2": 20.0, "m4": 35.0, "roster": 5, "snapshot_date": "2027-02-09"}
    assert p["first_snapshot_pending"] is False and p["current_targets"] == []
    boston = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: MAJLIS(org, "Boston")})
    assert boston.json()[0]["programs"][0]["headline"]["roster"] == 1
    other = await _other_dept_program(db, org)
    head = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: DEPT(org, "Maal")})
    assert [(d["department"], [x["program_uuid"] for x in d["programs"]]) for d in head.json()] == [("Maal", [other.program_uuid])]


async def test_departments_current_targets_status(db, org, admin_user):
    _ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 2, 9), dry_run=False)
    put = await call(db, admin_user.id, "put", f"/programs/{program.program_uuid}/targets?org_slug={org.slug}",
                     {admin_user.id: ALL(org)}, json=[{"quarter": 2, "metric": "M2", "value": 50}, {"quarter": 1, "metric": "M2", "value": 10}])
    assert put.status_code == 200 and len(put.json()) == 2
    r = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    [t] = next(d for d in r.json() if d["programs"])["programs"][0]["current_targets"]  # only the current quarter (Q2)
    assert (t["metric"], t["quarter"], t["target"], t["actual"], t["state"]) == ("M2", 2, 50.0, 20.0, "pace_behind")


# --- series and csv ------------------------------------------------------------------------------------------------


async def test_series_has_past_quarters_plus_today(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", f"/programs/{program.program_uuid}/series?org_slug={org.slug}", {admin_user.id: ALL(org)})
    assert r.status_code == 200
    pts = r.json()["points"]
    assert [(p["label"], p["as_of"]) for p in pts] == [("Q1", "2027-01-31"), ("Today", "2027-02-10")]
    assert pts[0]["national"]["m2"] == 20.0 and pts[1]["national"]["roster"] == 5
    assert [g["region"] for g in pts[0]["by_region"]] == ["Gulf", "Northeast"]
    bad = await call(db, admin_user.id, "get", f"/programs/{program.program_uuid}/series?org_slug={org.slug}&term=2026-27%0A", {admin_user.id: ALL(org)})
    assert bad.status_code == 422


async def test_csv_columns_and_formula_injection(db, org, admin_user):
    _ids, program = await world(db, org, with_extra_majlis="=HYPERLINK(1)")
    await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=102)
    r = await call(db, admin_user.id, "get", f"/programs/{program.program_uuid}/report.csv?org_slug={org.slug}&group=majlis", {admin_user.id: ALL(org)})
    assert r.status_code == 200
    lines = r.text.strip().splitlines()
    assert lines[0] == "region,majlis,roster,claimed,not_claimed,m1_Half,m2,m3,m4,m5,m5_scored"
    assert "'=HYPERLINK(1)" in r.text and ",=HYPERLINK" not in r.text
    assert any(line.startswith("Northeast,Boston,1,1,0,") for line in lines)


def test_csv_cell_neutralises_formula_prefixes():
    from src.routers.mka_goals import _csv_cell
    for bad in ("=1+1", "+1", "-1", "@x", "\tx", "\rx"):
        assert _csv_cell(bad) == "'" + bad
    assert _csv_cell("Dallas") == "Dallas" and _csv_cell(None) == "" and _csv_cell(12.5) == "12.5"


# --- writes --------------------------------------------------------------------------------------------------------


async def test_program_milestone_and_target_writes(db, org, admin_user, regular_user):
    await world(db, org)
    admin = {admin_user.id: ALL(org)}
    created = await call(db, admin_user.id, "post", f"/programs?org_slug={org.slug}", admin,
                         json={"department": "Tarbiyyat", "term": "2026-27", "name": "Second", "objective": "Learn", "course_ids": [1]})
    assert created.status_code == 200, created.text
    uuid = created.json()["program_uuid"]
    renamed = await call(db, admin_user.id, "patch", f"/programs/{uuid}?org_slug={org.slug}", admin, json={"name": "Renamed"})
    assert renamed.json()["name"] == "Renamed"
    ms = await call(db, admin_user.id, "post", f"/programs/{uuid}/milestones?org_slug={org.slug}", admin,
                    json={"name": "Half", "anchor_activity_id": 102})
    assert ms.status_code == 200
    mid = ms.json()["id"]
    assert (await call(db, admin_user.id, "patch", f"/programs/{uuid}/milestones/{mid}?org_slug={org.slug}", admin, json={"name": "H2"})).json()["name"] == "H2"
    detail = (await call(db, admin_user.id, "get", f"/programs/{uuid}?org_slug={org.slug}", admin)).json()
    assert detail["can_write"] is True and detail["milestones"][0]["valid"] is True and detail["courses"][0]["course_uuid"] == "course_gm1"
    copied = await call(db, admin_user.id, "post", f"/programs/{uuid}/copy?org_slug={org.slug}", admin)
    assert copied.status_code == 200 and copied.json()["term"] == "2027-28"
    tg = await call(db, admin_user.id, "put", f"/programs/{uuid}/targets?org_slug={org.slug}", admin,
                    json=[{"quarter": 1, "metric": "M1", "milestone_id": mid, "value": 40}])
    assert tg.status_code == 200 and tg.json()[0]["milestone_id"] == mid
    # a department head of the program's own department can write; another department's head cannot
    head = {regular_user.id: DEPT(org, "tarbiyyat")}
    assert (await call(db, regular_user.id, "patch", f"/programs/{uuid}?org_slug={org.slug}", head, json={"objective": "o"})).status_code == 200
    maal = {regular_user.id: DEPT(org, "Maal")}
    denied = await call(db, regular_user.id, "patch", f"/programs/{uuid}?org_slug={org.slug}", maal, json={"objective": "o"})
    assert denied.status_code == 403 and denied.json() == NOT_ALLOWED
    assert (await call(db, admin_user.id, "delete", f"/programs/{uuid}/milestones/{mid}?org_slug={org.slug}", admin)).status_code == 200
    assert (await call(db, admin_user.id, "delete", f"/programs/{uuid}?org_slug={org.slug}", admin)).status_code == 200
    gone = await call(db, admin_user.id, "get", f"/programs/{uuid}?org_slug={org.slug}", admin)
    assert gone.status_code == 403


async def test_member_courses_put_creates_default_programs(db, org, admin_user):
    await add_course(db, org.id, 5, "course_new", "New course", 2, base=500)
    async with session_client(db, admin_user.id) as c:
        put = await c.put(f"/api/v1/mka/members/courses?org_slug={org.slug}", json=[{"course_uuid": "course_new", "department": " Maal "}])
    assert put.status_code == 200
    programs = (await db.execute(select(MkaGoalProgram))).scalars().all()
    assert [(p.department, p.name, p.auto) for p in programs] == [("Maal", "New course", True)]


# --- query budget --------------------------------------------------------------------------------------------------


async def _count(engine, db, uid, path, scopes):
    statements: list[str] = []

    def listener(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", listener)
    try:
        r = await call(db, uid, "get", path, scopes)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", listener)
    assert r.status_code == 200, r.text
    return len(statements)


async def test_query_budget_independent_of_roster_size(db, engine, org, admin_user):
    _ids, program = await _setup_program(db, org)
    for uid in (11, 12):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")
    await write_snapshots(db, org.id, date(2027, 1, 31), dry_run=False)
    scopes = {admin_user.id: ALL(org)}
    uuid = program.program_uuid
    paths = {
        "snapshot": report(org, program, "&as_of=2027-01-31"),
        "reconstructed_past": report(org, program, "&as_of=2027-01-30"),
        "today": report(org, program),
        "series": f"/programs/{uuid}/series?org_slug={org.slug}",
        "csv": f"/programs/{uuid}/report.csv?org_slug={org.slug}",
    }
    small = {k: await _count(engine, db, admin_user.id, p, scopes) for k, p in paths.items()}
    await _add_members(db, [_member(org.id, n, majlis=f"M{n % 40}") for n in range(100, 1100)])
    big = {k: await _count(engine, db, admin_user.id, p, scopes) for k, p in paths.items()}
    assert small == big, (small, big)
    assert small["snapshot"] <= 8 and small["series"] <= 15, small
    assert small["today"] <= 11 and small["reconstructed_past"] <= 10, small


# --- fix round 1 ---------------------------------------------------------------------------------------------------


async def test_report_targets_cover_only_the_as_of_quarter_evaluated_at_as_of(db, org, admin_user):
    _ids, program = await world(db, org)
    scopes = {admin_user.id: ALL(org)}
    put = await call(db, admin_user.id, "put", f"/programs/{program.program_uuid}/targets?org_slug={org.slug}", scopes,
                     json=[{"quarter": 1, "metric": "M2", "value": 50}, {"quarter": 2, "metric": "M2", "value": 5},
                           {"quarter": 3, "metric": "M2", "value": 5}])
    assert put.status_code == 200
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-20"), scopes)
    [t] = r.json()["targets"]  # Q2 and Q3 targets are absent; today (2027-02-10) plays no part
    assert (t["quarter"], t["metric"], t["target"], t["actual"]) == (1, "M2", 50.0, 20.0)
    assert t["state"] == "pace_behind" and t["pace"] == pytest.approx(44.0, abs=0.1)
    # a date in the next quarter sees only that quarter's target
    later = await call(db, admin_user.id, "get", report(org, program), scopes)
    assert [x["quarter"] for x in later.json()["targets"]] == [2]


async def test_departments_refuses_own_and_none(db, org, regular_user):
    await world(db, org)
    for kind in ("own", "none"):
        scopes = {regular_user.id: Scope(kind, org.id, "none", regular_user.id)}
        r = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", scopes)
        assert r.status_code == 403 and r.json() == NOT_ALLOWED


async def test_another_orgs_program_uuid_gets_the_identical_403(db, org, other_org, admin_user):
    _ids, program = await world(db, org)
    now = "2026-12-17T00:00:00+00:00"
    foreign = MkaGoalProgram(org_id=other_org.id, department="Tarbiyyat", term="2026-27", name="Foreign", auto=False,
                             created_at=now, updated_at=now)
    db.add(foreign)
    await db.commit()
    scopes = {admin_user.id: ALL(org)}
    refused = await call(db, admin_user.id, "get", f"/programs/{foreign.program_uuid}/report?org_slug={org.slug}", scopes)
    unknown = await call(db, admin_user.id, "get", f"/programs/goalprog_nope/report?org_slug={org.slug}", scopes)
    assert refused.status_code == 403 and refused.text == unknown.text and refused.json() == NOT_ALLOWED


async def test_region_viewer_series_csv_and_departments_are_scoped(db, org, regular_user):
    _ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 2, 9), dry_run=False)
    scopes = {regular_user.id: REGION(org, "Northeast")}
    uuid, slug = program.program_uuid, org.slug
    series = (await call(db, regular_user.id, "get", f"/programs/{uuid}/series?org_slug={slug}", scopes)).json()
    assert all([g["region"] for g in pt["by_region"]] == ["Northeast"] and pt["national"]["roster"] == 1 for pt in series["points"])
    csv = await call(db, regular_user.id, "get", f"/programs/{uuid}/report.csv?org_slug={slug}", scopes)
    assert "Dallas" not in csv.text and "Boston" in csv.text
    dept = await call(db, regular_user.id, "get", f"/departments?org_slug={slug}", scopes)
    assert dept.json()[0]["programs"][0]["headline"]["roster"] == 1


async def test_series_term_must_match_the_program_and_audit_counts_region_groups(db, org, admin_user):
    _ids, program = await world(db, org)
    scopes = {admin_user.id: ALL(org)}
    uuid, slug = program.program_uuid, org.slug
    other = await call(db, admin_user.id, "get", f"/programs/{uuid}/series?org_slug={slug}&term=2025-26", scopes)
    assert other.status_code == 422
    ok = await call(db, admin_user.id, "get", f"/programs/{uuid}/series?org_slug={slug}&term=2026-27", scopes)
    assert ok.status_code == 200
    row = (await db.execute(select(MkaMemberViewAudit).where(MkaMemberViewAudit.action == "view_goals"))).scalars().one()
    assert row.row_count == 4  # Q1 and Today, two regions each


async def test_departments_admin_lists_every_configured_department_with_write_flag(db, org, admin_user, regular_user):
    await world(db, org)
    r = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    depts = {d["department"].lower(): d for d in r.json()}
    assert "atfal" not in depts and len(depts) > 3
    empty = next(d for d in depts.values() if not d["programs"])
    assert empty["can_write"] is True and empty["department_name"]
    assert depts["tarbiyyat"]["can_write"] is True and len(depts["tarbiyyat"]["programs"]) == 1
    boston = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: REGION(org, "Northeast")})
    assert boston.json() and all(d["can_write"] is False and d["programs"] for d in boston.json())


async def test_departments_head_sees_only_own_even_when_empty(db, org, regular_user):
    await world(db, org)
    r = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: DEPT(org, "Maal")})
    assert [(d["department"], d["can_write"]) for d in r.json()] == [("Maal", True)]
    assert r.json()[0]["programs"] == []


async def test_program_detail_carries_course_ids_and_lessons(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", f"/programs/{program.program_uuid}?org_slug={org.slug}", {admin_user.id: ALL(org)})
    body = r.json()
    assert body["course_ids"] == [1] and body["lessons_total"] == 4
    assert [(x["activity_id"], x["course_id"], x["index"]) for x in body["lessons"]] == [(101, 1, 0), (102, 1, 1), (103, 1, 2), (104, 1, 3)]
    assert set(body["lessons"][0]) == {"activity_id", "name", "chapter_name", "course_id", "index"}


# --- final review fixes --------------------------------------------------------------------------------------------


async def test_backfilled_snapshot_reports_scores_as_not_recorded(db, org, admin_user):
    _ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 1, 31), dry_run=False, with_scores=False)
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), {admin_user.id: ALL(org)})
    body = r.json()
    assert body["sources"]["m2"] == "snapshot" and body["sources"]["m5"] == "not_recorded"
    assert body["national"]["m5"] is None


async def _put_targets(db, admin_user, org, program, items):
    r = await call(db, admin_user.id, "put", f"/programs/{program.program_uuid}/targets?org_slug={org.slug}",
                   {admin_user.id: ALL(org)}, json=items)
    assert r.status_code == 200, r.text


async def test_report_at_a_past_quarter_end_gives_the_closed_verdict(db, org, admin_user):
    _ids, program = await world(db, org)
    scopes = {admin_user.id: ALL(org)}
    await _put_targets(db, admin_user, org, program, [
        {"quarter": 1, "metric": "M2", "value": 10}, {"quarter": 1, "metric": "M4", "value": 90}])
    r = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), scopes)  # today is 2027-02-10
    states = {t["metric"]: (t["state"], t["pace"]) for t in r.json()["targets"]}
    assert states == {"M2": ("on_track", None), "M4": ("behind", None)}
    # while the quarter-end day is still today, it is not closed yet: pace
    same_day = await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), scopes, today=date(2027, 1, 31))
    assert {t["state"] for t in same_day.json()["targets"]} <= {"pace_ahead", "pace_behind"}


async def test_departments_shows_the_last_closed_quarter_verdict_from_the_snapshot_at_its_end(db, org, admin_user):
    _ids, program = await world(db, org)
    await _put_targets(db, admin_user, org, program, [
        {"quarter": 1, "metric": "M2", "value": 10}, {"quarter": 1, "metric": "M4", "value": 90},
        {"quarter": 1, "metric": "M3", "value": 1}, {"quarter": 2, "metric": "M2", "value": 99}])
    scopes = {admin_user.id: ALL(org)}
    path = f"/departments?org_slug={org.slug}"
    p = next(d for d in (await call(db, admin_user.id, "get", path, scopes)).json() if d["programs"])["programs"][0]
    assert p["last_quarter"] == 1  # Q1 ended 2027-01-31, today is 2027-02-10
    assert [(t["metric"], t["state"]) for t in p["last_quarter_targets"]] == [
        ("M2", "no_data"), ("M3", "no_data"), ("M4", "no_data")]  # no snapshot at 2027-01-31 yet
    await write_snapshots(db, org.id, date(2027, 1, 31), dry_run=False)
    await write_snapshots(db, org.id, date(2027, 2, 9), dry_run=False)  # a later snapshot must not be used for Q1
    p = next(d for d in (await call(db, admin_user.id, "get", path, scopes)).json() if d["programs"])["programs"][0]
    got = {t["metric"]: (t["state"], t["actual"], t["quarter"]) for t in p["last_quarter_targets"]}
    q1 = (await call(db, admin_user.id, "get", report(org, program, "&as_of=2027-01-31"), scopes)).json()["national"]
    assert got == {"M2": ("on_track", q1["m2"], 1), "M3": ("on_track", q1["m3"], 1), "M4": ("behind", q1["m4"], 1)}
    assert q1["m2"] == 20.0 and q1["m3"] == 6  # the Feb 5 step is after the quarter end


async def test_departments_last_quarter_is_scoped_and_none_before_a_quarter_closes(db, org, admin_user, regular_user):
    _ids, program = await world(db, org)
    await write_snapshots(db, org.id, date(2027, 1, 31), dry_run=False)
    await _put_targets(db, admin_user, org, program, [{"quarter": 1, "metric": "M2", "value": 10}])
    boston = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: MAJLIS(org, "Boston")})
    [t] = boston.json()[0]["programs"][0]["last_quarter_targets"]
    assert t["actual"] == 0.0 and t["state"] == "behind"  # Boston's one member had not finished at Q1 end (admin sees 20 %)
    early = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)}, today=date(2026, 12, 1))
    prog = next(d for d in early.json() if d["programs"])["programs"][0]
    assert prog["last_quarter"] is None and prog["last_quarter_targets"] == []


async def test_departments_takes_a_term_parameter(db, org, admin_user):
    _ids, program = await world(db, org)
    old = await create_program(db, ALL(org), department="Tarbiyyat", term="2025-26", name="Old", objective=None, course_ids=[1])
    scopes = {admin_user.id: ALL(org)}
    base = f"/departments?org_slug={org.slug}"
    cur = next(d for d in (await call(db, admin_user.id, "get", base, scopes)).json() if d["programs"])
    assert [p["program_uuid"] for p in cur["programs"]] == [program.program_uuid]
    prev = next(d for d in (await call(db, admin_user.id, "get", base + "&term=2025-26", scopes)).json() if d["programs"])
    assert [p["program_uuid"] for p in prev["programs"]] == [old.program_uuid]
    # a closed term shows no "current" targets (no current quarter) but does show its last closed quarter (Q4)
    assert prev["programs"][0]["current_targets"] == [] and prev["programs"][0]["last_quarter"] == 4
    for bad in ("2025-27", "garbage", "2025-26%0A"):
        assert (await call(db, admin_user.id, "get", base + f"&term={bad}", scopes)).status_code == 422


# --- course names on cards and the member-wide courses flag ---------------------------------------------------------


async def test_departments_carry_program_courses_in_order(db, org, admin_user):
    _ids, program = await world(db, org)
    r = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    prog = next(d for d in r.json() if d["department"].lower() == "tarbiyyat")["programs"][0]
    assert prog["program_uuid"] == program.program_uuid
    assert [c["name"] for c in prog["courses"]] == ["Course 1"] and set(prog["courses"][0]) == {"course_uuid", "name"}


async def test_can_manage_member_courses_true_for_admin_false_for_department_head(db, org, admin_user, regular_user):
    _ids, program = await world(db, org)
    admin = await call(db, admin_user.id, "get", f"/departments?org_slug={org.slug}", {admin_user.id: ALL(org)})
    assert admin.json() and all(d["can_manage_member_courses"] is True for d in admin.json())
    head = await call(db, regular_user.id, "get", f"/departments?org_slug={org.slug}", {regular_user.id: DEPT(org, "tarbiyyat")})
    assert head.status_code == 200 and head.json()
    assert all(d["can_manage_member_courses"] is False for d in head.json())
    path = f"/programs/{program.program_uuid}?org_slug={org.slug}"
    assert (await call(db, admin_user.id, "get", path, {admin_user.id: ALL(org)})).json()["can_manage_member_courses"] is True
    detail = await call(db, regular_user.id, "get", path, {regular_user.id: DEPT(org, "tarbiyyat")})
    assert detail.json()["can_manage_member_courses"] is False
