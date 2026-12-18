"""MKA fork: department goals metrics engine tests. Synthetic data only (example.invalid emails)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import event, insert
from sqlmodel import select

from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentTaskTypeEnum,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
    GradingTypeEnum,
)
from src.db.mka_member import MkaMember
from src.db.trail_runs import StatusEnum, TrailRun
from src.db.trail_steps import TrailStep
from src.db.trails import Trail
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_calendar import cutoff
from src.services.mka.goals_metrics import reconstruct, summarize
from src.services.mka.goals_programs import add_milestone, create_program
from src.tests.routers.mka_compliance_world import NOW, add_course, add_user

def ALL(org):  # noqa: N802
    return Scope("all", org.id, "admin_role", 1)


def MAJLIS(org, m):  # noqa: N802
    return Scope("filtered", org.id, "attribute_filter", 7, filter_field="majlis", filter_value=m)


def _member(org_id: int, n: int, *, majlis: str = "Dallas", region: str = "Gulf", user_id=None, link_status=None):
    return {
        "org_id": org_id, "sf_contact_id": f"003{n:015d}", "first_name": f"F{n}", "last_name": f"L{n}",
        "amc_id": f"AMC{n:04d}", "sf_email": f"m{n}@example.invalid", "majlis": majlis, "region": region,
        "tanzeem": "khuddam", "sf_status": "Active", "active": True, "user_id": user_id, "claim_epoch": 0,
        "link_status": link_status, "created_at": datetime(2026, 1, 1), "updated_at": datetime(2026, 1, 1),
    }


async def _add_members(db, rows):
    await db.execute(insert(MkaMember), rows)
    await db.commit()


async def _add_step(db, org_id: int, uid: int, cid: int, aid: int, day: str):
    """Insert a completed TrailStep, creating Trail + TrailRun if needed."""
    trail = (await db.execute(
        select(Trail).where(Trail.user_id == uid, Trail.org_id == org_id)
    )).scalars().first()
    if trail is None:
        db.add(Trail(id=uid, user_id=uid, org_id=org_id, trail_uuid=f"trail_{uid}",
                     creation_date=NOW, update_date=NOW))
        await db.commit()
        trail = await db.get(Trail, uid)
    run = (await db.execute(
        select(TrailRun).where(TrailRun.trail_id == trail.id, TrailRun.course_id == cid)
    )).scalars().first()
    if run is None:
        run = TrailRun(trail_id=trail.id, course_id=cid, org_id=org_id, user_id=uid,
                       status=StatusEnum.STATUS_IN_PROGRESS, creation_date=NOW, update_date=NOW)
        db.add(run)
        await db.commit()
        await db.refresh(run)
    db.add(TrailStep(complete=True, teacher_verified=False, grade="", data={},
                     trailrun_id=run.id, trail_id=trail.id, activity_id=aid, course_id=cid,
                     org_id=org_id, user_id=uid, creation_date=f"{day} 10:00:00.000000",
                     update_date=f"{day} 10:00:00.000000"))
    await db.commit()


async def _setup_program(db, org, cid=1, n_lessons=4):
    """Create a course, member-course setting, and program. Returns (activity_ids, program)."""
    ids = await add_course(db, org.id, cid, f"course_gm{cid}", f"Course {cid}", n_lessons, base=cid * 100)
    from src.db.mka_member import MkaMemberCourse
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": cid, "department": "Tarbiyyat"}])
    await db.commit()
    program = await create_program(
        db, ALL(org), department="Tarbiyyat", term="2026-27", name=f"Course {cid}",
        objective=None, course_ids=[cid],
    )
    return ids, program


# --- tests ---------------------------------------------------------------------------------------------------------


async def test_four_metrics_by_hand(db, org):
    ids, program = await _setup_program(db, org)  # lessons: 101, 102, 103, 104
    # Milestone anchored at index 1 (activity 102): prefix = [101, 102]
    milestone = await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])

    for uid in (11, 12, 13):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")

    await _add_members(db, [
        _member(org.id, 1),                         # unclaimed
        _member(org.id, 2, user_id=11),             # linked, 0/4 done
        _member(org.id, 3, user_id=12),             # linked, 2/4 done (101, 102)
        _member(org.id, 4, user_id=13),             # linked, 4/4 done
    ])
    for aid in (101, 102):
        await _add_step(db, org.id, 12, 1, aid, "2027-01-15")
    for aid in (101, 102, 103, 104):
        await _add_step(db, org.id, 13, 1, aid, "2027-01-15")

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    cells = data[c]
    assert len(cells) == 1
    cell = cells[0]
    assert cell.roster == 4
    assert cell.claimed == 3
    assert cell.lesson_count == 4
    assert cell.completed == 1
    assert cell.in_progress == 1
    assert cell.not_started == 1
    assert cell.lessons_done_sum == 6  # 0 + 2 + 4
    assert abs(cell.progress_sum - 1.5) < 1e-9  # 0/4 + 2/4 + 4/4

    s = summarize(cells, [milestone.id], [])
    assert s["m1"][milestone.id] == 50.0   # 2 of 4 completed prefix [101, 102]
    assert s["m2"] == 25.0                 # 1 of 4 completed all
    assert s["m3"] == 6                    # total lessons done
    assert s["m4"] == 37.5                 # 1.5/4 * 100
    assert s["avg_progress_claimed"] == 50.0  # 1.5/3 * 100


async def test_cutoff_excludes_later_steps(db, org):
    _ids, program = await _setup_program(db, org, n_lessons=4)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])

    # 2 steps before Feb 1, 2 after
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")
    await _add_step(db, org.id, 11, 1, 102, "2027-01-20")
    await _add_step(db, org.id, 11, 1, 103, "2027-03-15")
    await _add_step(db, org.id, 11, 1, 104, "2027-03-20")

    c_jan = cutoff(date(2027, 1, 31))
    c_apr = cutoff(date(2027, 4, 30))
    data = await reconstruct(db, ALL(org), program, [c_jan, c_apr], with_scores=False)

    jan_cell = data[c_jan][0]
    apr_cell = data[c_apr][0]
    assert jan_cell.lessons_done_sum == 2
    assert apr_cell.lessons_done_sum == 4


async def test_duplicate_steps_counted_once(db, org):
    ids, program = await _setup_program(db, org, n_lessons=4)
    milestone = await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")

    # Same (user, activity) completed again through a SECOND Trail + TrailRun (the unique keys are per trail/run).
    trail = Trail(id=9011, user_id=11, org_id=org.id, trail_uuid="trail_dup_11", creation_date=NOW, update_date=NOW)
    db.add(trail)
    await db.commit()
    run2 = TrailRun(trail_id=trail.id, course_id=1, org_id=org.id, user_id=11,
                    status=StatusEnum.STATUS_IN_PROGRESS, creation_date=NOW, update_date=NOW)
    db.add(run2)
    await db.commit()
    await db.refresh(run2)
    db.add(TrailStep(complete=True, teacher_verified=False, grade="", data={},
                     trailrun_id=run2.id, trail_id=trail.id, activity_id=101, course_id=1,
                     org_id=org.id, user_id=11, creation_date="2027-01-16 10:00:00.000000",
                     update_date="2027-01-16 10:00:00.000000"))
    await db.commit()
    rows = (await db.execute(select(TrailStep).where(TrailStep.user_id == 11, TrailStep.activity_id == 101))).scalars().all()
    assert len(rows) == 2

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    cell = data[c][0]
    assert cell.lessons_done_sum == 1
    assert cell.in_progress == 1
    s = summarize(data[c], [milestone.id], [])
    assert s["m1"][milestone.id] == 0.0  # prefix needs 101 and 102


async def test_incomplete_step_ignored(db, org):
    _ids, program = await _setup_program(db, org, n_lessons=2)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])

    # Insert an incomplete step directly
    trail = Trail(id=11, user_id=11, org_id=org.id, trail_uuid="trail_11", creation_date=NOW, update_date=NOW)
    db.add(trail)
    await db.commit()
    run = TrailRun(id=110, trail_id=11, course_id=1, org_id=org.id, user_id=11,
                   status=StatusEnum.STATUS_IN_PROGRESS, creation_date=NOW, update_date=NOW)
    db.add(run)
    await db.commit()
    db.add(TrailStep(complete=False, teacher_verified=False, grade="", data={},
                     trailrun_id=110, trail_id=11, activity_id=101, course_id=1,
                     org_id=org.id, user_id=11, creation_date="2027-01-15 10:00:00.000000",
                     update_date="2027-01-15 10:00:00.000000"))
    await db.commit()

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    cell = data[c][0]
    assert cell.lessons_done_sum == 0
    assert cell.not_started == 1


async def test_empty_program_and_empty_scope_give_none(db, org):
    # Empty program: no courses, no lessons
    # create_program requires at least one course, so we build one manually
    from src.db.mka_goals import MkaGoalProgram
    now = datetime.now().isoformat()
    program = MkaGoalProgram(org_id=org.id, department="Tarbiyyat", term="2026-27", name="Empty",
                             auto=False, created_at=now, updated_at=now)
    db.add(program)
    await db.commit()
    await db.refresh(program)

    await _add_members(db, [_member(org.id, 1)])

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    cells = data[c]
    s = summarize(cells, [], [])
    assert s["roster"] == 1
    assert s["lesson_count"] == 0
    assert s["m2"] is None
    assert s["m4"] is None

    # Empty scope: majlis filter with no matching members
    _ids, program2 = await _setup_program(db, org, cid=2, n_lessons=2)
    await _add_members(db, [_member(org.id, 2, majlis="Houston")])
    data2 = await reconstruct(db, MAJLIS(org, "Nowhere"), program2, [c], with_scores=False)
    cells2 = data2[c]
    assert cells2 == []
    s2 = summarize(cells2, [], [])
    assert s2["roster"] == 0
    assert s2["m2"] is None
    assert s2["m4"] is None


async def test_invalid_milestone_reports_none(db, org):
    _ids, program = await _setup_program(db, org, n_lessons=2)
    # Create a milestone with an anchor that is NOT in the program's lessons
    other_ids = await add_course(db, org.id, 99, "course_other", "Other", 1, base=900)
    from src.db.mka_goals import MkaGoalMilestone
    now = datetime.now().isoformat()
    bad_milestone = MkaGoalMilestone(program_id=program.id, name="Bad",
                                     anchor_activity_id=other_ids[0], created_at=now)
    db.add(bad_milestone)
    await db.commit()
    await db.refresh(bad_milestone)

    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    cells = data[c]
    s = summarize(cells, [bad_milestone.id], [])
    assert s["m1"][bad_milestone.id] is None


async def test_valid_milestone_nobody_reached_is_zero(db, org):
    ids, program = await _setup_program(db, org, n_lessons=4)
    milestone = await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")  # only 1 of the 2 prefix lessons

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    s = summarize(data[c], [milestone.id], [])
    assert s["m1"][milestone.id] == 0.0


async def test_scores_graded_only_and_coverage(db, org):
    ids, program = await _setup_program(db, org, n_lessons=1)
    for uid in (21, 22, 23, 24):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await _add_members(db, [
        _member(org.id, 1, user_id=21),
        _member(org.id, 2, user_id=22),
        _member(org.id, 3, user_id=23),
        _member(org.id, 4, user_id=24),
    ])

    # Assignment 1: graded, threshold 70, one task worth 100
    asg1 = Assignment(id=501, title="A1", description="d", grading_type=GradingTypeEnum.PERCENTAGE,
                      org_id=org.id, course_id=1, chapter_id=1, activity_id=ids[0],
                      assignment_uuid="asg_501", pass_threshold_percentage=70, ungraded=False,
                      creation_date=NOW, update_date=NOW)
    db.add(asg1)
    db.add(AssignmentTask(id=601, assignment_task_uuid="at_601", assignment_id=501, org_id=org.id,
                          course_id=1, chapter_id=1, activity_id=ids[0], max_grade_value=100,
                          title="Task 1", description="d", hint="h",
                          assignment_type=AssignmentTaskTypeEnum.NUMBER_ANSWER,
                          creation_date=NOW, update_date=NOW))
    # Assignment 2: ungraded (should be ignored)
    asg2 = Assignment(id=502, title="A2", description="d", grading_type=GradingTypeEnum.PERCENTAGE,
                      org_id=org.id, course_id=1, chapter_id=1, activity_id=ids[0],
                      assignment_uuid="asg_502", ungraded=True,
                      creation_date=NOW, update_date=NOW)
    db.add(asg2)
    await db.commit()

    # Submissions
    db.add(AssignmentUserSubmission(
        user_id=21, assignment_id=501, grade=80, submission_status=AssignmentUserSubmissionStatus.GRADED,
        attempt_number=1, creation_date=NOW, update_date=NOW,
        assignmentusersubmission_uuid="aus_21_501"))
    db.add(AssignmentUserSubmission(
        user_id=22, assignment_id=501, grade=60, submission_status=AssignmentUserSubmissionStatus.GRADED,
        attempt_number=1, creation_date=NOW, update_date=NOW,
        assignmentusersubmission_uuid="aus_22_501"))
    db.add(AssignmentUserSubmission(
        user_id=23, assignment_id=501, grade=0, submission_status=AssignmentUserSubmissionStatus.SUBMITTED,
        attempt_number=1, creation_date=NOW, update_date=NOW,
        assignmentusersubmission_uuid="aus_23_501"))
    # Ungraded assignment submission (should be ignored)
    db.add(AssignmentUserSubmission(
        user_id=24, assignment_id=502, grade=90, submission_status=AssignmentUserSubmissionStatus.GRADED,
        attempt_number=1, creation_date=NOW, update_date=NOW,
        assignmentusersubmission_uuid="aus_24_502"))
    await db.commit()

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=True)
    cells = data[c]
    s = summarize(cells, [], [501])

    assert s["m5"] == 70.0  # mean(80, 60)
    assert s["m5_coverage"] == {"scored": 2, "roster": 4}
    assert s["m5p"][501] == 25.0  # 1 of 4 passed (only uid 21 with 80% >= threshold 70)


async def test_null_ungraded_assignment_is_scored(db, org):
    ids, program = await _setup_program(db, org, n_lessons=1)
    await add_user(db, org.id, 31, "u31@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=31)])
    db.add(Assignment(id=511, title="A", description="d", grading_type=GradingTypeEnum.PERCENTAGE,
                      org_id=org.id, course_id=1, chapter_id=1, activity_id=ids[0],
                      assignment_uuid="asg_511", ungraded=None, creation_date=NOW, update_date=NOW))
    db.add(AssignmentTask(id=611, assignment_task_uuid="at_611", assignment_id=511, org_id=org.id,
                          course_id=1, chapter_id=1, activity_id=ids[0], max_grade_value=100,
                          title="T", description="d", hint="h",
                          assignment_type=AssignmentTaskTypeEnum.NUMBER_ANSWER,
                          creation_date=NOW, update_date=NOW))
    db.add(AssignmentUserSubmission(
        user_id=31, assignment_id=511, grade=90, submission_status=AssignmentUserSubmissionStatus.GRADED,
        attempt_number=1, creation_date=NOW, update_date=NOW, assignmentusersubmission_uuid="aus_31_511"))
    await db.commit()

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=True)
    s = summarize(data[c], [], [511])
    assert s["m5"] == 90.0
    assert s["m5_coverage"] == {"scored": 1, "roster": 1}


async def test_provisional_link_counts_as_claimed_and_unconfirmed(db, org):
    _ids, program = await _setup_program(db, org, n_lessons=2)
    for uid in (41, 42):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await _add_members(db, [
        _member(org.id, 1, user_id=41, link_status="provisional"),
        _member(org.id, 2, user_id=42, link_status="confirmed"),
        _member(org.id, 3),
    ])
    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, ALL(org), program, [c], with_scores=False)
    s = summarize(data[c], [], [])
    assert s["claimed"] == 2
    assert s["unconfirmed"] == 1
    assert s["not_claimed"] == 1


async def test_scope_majlis_viewer_sees_only_own_cells(db, org):
    _ids, program = await _setup_program(db, org, n_lessons=2)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [
        _member(org.id, 1, majlis="Dallas", user_id=11),
        _member(org.id, 2, majlis="Houston"),
    ])

    c = cutoff(date(2027, 1, 31))
    data = await reconstruct(db, MAJLIS(org, "Dallas"), program, [c], with_scores=False)
    cells = data[c]
    assert len(cells) == 1
    assert cells[0].majlis == "Dallas"
    assert cells[0].roster == 1


async def test_query_budget_constant(db, org, engine):
    """Query count must be identical for 10 and 1000 members (single-course program)."""
    from sqlalchemy import delete

    from src.db.mka_member import MkaMemberCourse
    from src.db.user_organizations import UserOrganization
    from src.db.users import User

    async def _populate_and_measure(n_members: int, uid_start: int, member_start: int) -> int:
        uids = list(range(uid_start, uid_start + n_members))
        for uid in uids:
            await add_user(db, org.id, uid, f"qb{uid}@example.invalid")

        members = [_member(org.id, member_start + i, majlis=f"M{i % 5}", region=f"R{i % 2}", user_id=uids[i])
                   for i in range(n_members)]
        await _add_members(db, members)

        await db.execute(insert(Trail), [
            {"id": uid, "user_id": uid, "org_id": org.id, "trail_uuid": f"trail_{uid}",
                 "creation_date": NOW, "update_date": NOW}
            for uid in uids
        ])
        await db.execute(insert(TrailRun), [
            {"id": uid, "trail_id": uid, "course_id": 1, "org_id": org.id, "user_id": uid,
                 "status": StatusEnum.STATUS_IN_PROGRESS, "creation_date": NOW, "update_date": NOW}
            for uid in uids
        ])
        steps = [
            {"complete": True, "teacher_verified": False, "grade": "", "data": {},
                 "trailrun_id": uid, "trail_id": uid, "activity_id": 101 + (uid % 4), "course_id": 1,
                 "org_id": org.id, "user_id": uid, "creation_date": "2027-01-15 10:00:00.000000",
                 "update_date": "2027-01-15 10:00:00.000000"}
            for uid in uids
        ]
        for i in range(0, len(steps), 1000):
            await db.execute(insert(TrailStep), steps[i:i + 1000])
        await db.commit()

        program = await create_program(
            db, ALL(org), department="Tarbiyyat", term="2026-27", name="QB Course",
            objective=None, course_ids=[1],
        )
        await add_milestone(db, ALL(org), program, name="QB half", anchor_activity_id=102)

        statements: list[str] = []
        sync_engine = engine.sync_engine
        def listener(conn, cursor, statement, params, context, executemany):
            statements.append(statement)

        event.listen(sync_engine, "before_cursor_execute", listener)
        try:
            c = cutoff(date(2027, 1, 31))
            await reconstruct(db, ALL(org), program, [c], with_scores=True)
        finally:
            event.remove(sync_engine, "before_cursor_execute", listener)

        return len(statements)

    # Set up course (once)
    await add_course(db, org.id, 1, "course_qb", "QB Course", 4, base=100)
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": 1, "department": "Tarbiyyat"}])
    await db.commit()

    # Run with 10 members
    count_10 = await _populate_and_measure(10, uid_start=10000, member_start=1)

    # Clean up member-related data only (keep course/program structure)
    from src.db.mka_goals import MkaGoalMilestone, MkaGoalProgram, MkaGoalProgramCourse
    await db.execute(delete(MkaGoalMilestone))
    await db.execute(delete(MkaGoalProgramCourse))
    await db.execute(delete(MkaGoalProgram))
    await db.execute(delete(TrailStep))
    await db.execute(delete(TrailRun))
    await db.execute(delete(Trail))
    await db.execute(delete(MkaMember))
    await db.execute(delete(UserOrganization))
    await db.execute(delete(User))
    await db.commit()

    # Run with 1000 members (different IDs to avoid conflicts)
    count_1000 = await _populate_and_measure(1000, uid_start=20000, member_start=100)

    assert count_10 == count_1000, f"Query count differs: {count_10} vs {count_1000}"
    assert count_1000 <= 6, f"Query budget exceeded: {count_1000}"
