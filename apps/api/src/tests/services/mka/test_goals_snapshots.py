"""MKA fork: nightly goal snapshot writer/reader tests. Synthetic data only (example.invalid emails)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import delete, insert
from sqlmodel import select

from src.db.mka_goals import MkaGoalMilestone, MkaGoalSnapshot
from src.db.mka_member import MkaMember, MkaMemberCourse
from src.db.trail_steps import TrailStep
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_metrics import summarize
from src.services.mka.goals_programs import add_milestone, can_read, create_program
from src.services.mka.goals_snapshots import cells_at, write_snapshots
from src.tests.routers.mka_compliance_world import NOW, add_course, add_user


def ALL(org):
    return Scope("all", org.id, "admin_role", 1)


def MAJLIS(org, m):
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
    from src.db.trail_runs import StatusEnum, TrailRun
    from src.db.trails import Trail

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
    ids = await add_course(db, org.id, cid, f"course_gm{cid}", f"Course {cid}", n_lessons, base=cid * 100)
    await db.execute(insert(MkaMemberCourse), [{"org_id": org.id, "course_id": cid, "department": "Tarbiyyat"}])
    await db.commit()
    program = await create_program(
        db, ALL(org), department="Tarbiyyat", term="2026-27", name=f"Course {cid}",
        objective=None, course_ids=[cid],
    )
    return ids, program


# --- tests ---------------------------------------------------------------------------------------------------------


async def test_write_is_idempotent(db, org):
    ids, program = await _setup_program(db, org)
    await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    for uid in (11, 12):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await _add_members(db, [
        _member(org.id, 1, user_id=11),
        _member(org.id, 2, user_id=12, majlis="Houston"),
    ])
    for aid in (101, 102):
        await _add_step(db, org.id, 11, 1, aid, "2027-01-15")

    day = date(2027, 1, 31)
    r1 = await write_snapshots(db, org.id, day, dry_run=False)
    count1 = (await db.execute(
        select(MkaGoalSnapshot).where(MkaGoalSnapshot.program_id == program.id)
    )).scalars().all()

    r2 = await write_snapshots(db, org.id, day, dry_run=False)
    count2 = (await db.execute(
        select(MkaGoalSnapshot).where(MkaGoalSnapshot.program_id == program.id)
    )).scalars().all()

    assert r1["rows"] == r2["rows"]
    assert len(count1) == len(count2)
    assert r1["dry_run"] is False


async def test_snapshot_wins_over_changed_trail(db, org):
    _ids, program = await _setup_program(db, org)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    for aid in (101, 102, 103):
        await _add_step(db, org.id, 11, 1, aid, "2027-01-15")

    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)

    # Delete one TrailStep after the snapshot
    await db.execute(
        delete(TrailStep).where(TrailStep.user_id == 11, TrailStep.activity_id == 103)
    )
    await db.commit()

    result = await cells_at(db, ALL(org), program, day, [], [])
    assert result is not None
    cells, sources = result
    assert sources["m3"] == "snapshot"
    # The snapshot captured lessons_done_sum=3 before the step was deleted
    total_lessons = sum(c.lessons_done_sum for c in cells)
    assert total_lessons == 3


async def test_new_milestone_falls_back(db, org):
    ids, program = await _setup_program(db, org)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")

    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)

    # Create a NEW milestone after the snapshot
    new_ms = await add_milestone(db, ALL(org), program, name="Late", anchor_activity_id=ids[2])

    result = await cells_at(db, ALL(org), program, day, [new_ms.id], [])
    assert result is not None
    _, sources = result
    assert sources[f"m1:{new_ms.id}"] == "reconstructed"


async def test_dry_run_writes_nothing(db, org):
    _ids, program = await _setup_program(db, org)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")

    day = date(2027, 1, 31)
    r = await write_snapshots(db, org.id, day, dry_run=True)
    assert r["dry_run"] is True
    assert r["programs"] >= 1

    rows = (await db.execute(
        select(MkaGoalSnapshot).where(MkaGoalSnapshot.program_id == program.id)
    )).scalars().all()
    assert len(rows) == 0


async def test_cells_at_filters_majlis_scope(db, org):
    _ids, program = await _setup_program(db, org)
    for uid in (11, 12):
        await add_user(db, org.id, uid, f"u{uid}@example.invalid")
    await _add_members(db, [
        _member(org.id, 1, majlis="Dallas", user_id=11),
        _member(org.id, 2, majlis="Houston", user_id=12),
    ])
    await _add_step(db, org.id, 11, 1, 101, "2027-01-15")
    await _add_step(db, org.id, 12, 1, 101, "2027-01-15")

    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)

    result = await cells_at(db, MAJLIS(org, "Dallas"), program, day, [], [])
    assert result is not None
    cells, _ = result
    assert len(cells) == 1
    assert cells[0].majlis.strip().casefold() == "dallas"
    assert cells[0].roster == 1


async def test_cells_at_returns_none_when_no_snapshot(db, org):
    _ids, program = await _setup_program(db, org)
    result = await cells_at(db, ALL(org), program, date(2099, 1, 1), [], [])
    assert result is None


async def test_cells_at_unknown_filter_fails_closed(db, org):
    _ids, program = await _setup_program(db, org)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)

    def filtered(field, value):
        return Scope("filtered", org.id, "attribute_filter", 7, filter_field=field, filter_value=value)

    for scope in (filtered(None, "Dallas"), filtered("tanzeem", "khuddam"), filtered("majlis", ""), filtered("region", None)):
        result = await cells_at(db, scope, program, day, [], [])
        assert result is not None
        assert result[0] == []

    # A department filter limits courses, not members: all rows stay.
    result = await cells_at(db, filtered("department", "Tarbiyyat"), program, day, [], [])
    assert result is not None and len(result[0]) == 1


async def test_invalid_milestone_stays_absent_in_snapshot(db, org):
    ids, program = await _setup_program(db, org)
    good = await add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    other_ids = await add_course(db, org.id, 99, "course_other", "Other", 1, base=900)
    bad = MkaGoalMilestone(program_id=program.id, name="Bad", anchor_activity_id=other_ids[0],
                           created_at=datetime.now().isoformat())
    db.add(bad)
    await db.commit()
    await db.refresh(bad)

    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)

    result = await cells_at(db, ALL(org), program, day, [good.id, bad.id], [])
    assert result is not None
    cells, _ = result
    assert all(bad.id not in c.milestones for c in cells)
    assert all(good.id in c.milestones for c in cells)
    s = summarize(cells, [good.id, bad.id], [])
    assert s["m1"][bad.id] is None
    assert s["m1"][good.id] == 0.0


async def _snapshotted(db, org):
    _ids, program = await _setup_program(db, org)
    await add_user(db, org.id, 11, "u11@example.invalid")
    await _add_members(db, [_member(org.id, 1, user_id=11)])
    day = date(2027, 1, 31)
    await write_snapshots(db, org.id, day, dry_run=False)
    return program, day


async def test_cells_at_foreign_org_scope_gets_no_rows(db, org):
    program, day = await _snapshotted(db, org)
    foreign = Scope("all", org.id + 999, "admin_role", 1)
    result = await cells_at(db, foreign, program, day, [], [])
    assert result is None or result[0] == []


async def test_cells_at_none_scope_gets_no_rows(db, org):
    program, day = await _snapshotted(db, org)
    result = await cells_at(db, Scope("none", org.id, "none"), program, day, [], [])
    assert result is not None and result[0] == []


async def test_cells_at_own_scope_follows_can_read(db, org):
    program, day = await _snapshotted(db, org)
    own = Scope("own", org.id, "author", 5, own_course_ids=frozenset({1}))
    assert can_read(own, program) is False
    result = await cells_at(db, own, program, day, [], [])
    assert result is not None and result[0] == []


# --- final review fixes (I5: scores_recorded) ----------------------------------------------------------------------


async def test_snapshot_without_scores_reads_as_not_recorded(db, org):
    program, _day = await _snapshotted(db, org)
    day = date(2027, 1, 30)
    await write_snapshots(db, org.id, day, dry_run=False, with_scores=False)
    rows = (await db.execute(select(MkaGoalSnapshot).where(MkaGoalSnapshot.snapshot_date == "2027-01-30"))).scalars().all()
    assert rows and all(r.scores_recorded is False and r.scored_count == 0 and r.score_sum == 0 and r.passed == {} for r in rows)
    cells, sources = await cells_at(db, ALL(org), program, day, [], [])
    assert sources["m5"] == "not_recorded" and sources["m5p"] == "not_recorded" and sources["m2"] == "snapshot"
    # a normal snapshot (default) still reads as recorded
    _cells, normal = await cells_at(db, ALL(org), program, date(2027, 1, 31), [], [])
    assert normal["m5"] == "snapshot" and normal["m5p"] == "snapshot"


async def test_backfill_without_scores_never_overwrites_recorded_scores(db, org):
    program, day = await _snapshotted(db, org)  # scored snapshot for 2027-01-31
    rows = (await db.execute(select(MkaGoalSnapshot).where(MkaGoalSnapshot.program_id == program.id))).scalars().all()
    for r in rows:
        r.scored_count, r.score_sum = 3, 210.0
        db.add(r)
    await db.commit()
    result = await write_snapshots(db, org.id, day, dry_run=False, with_scores=False)
    assert result["skipped"] == 1 and result["rows"] == 0
    after = (await db.execute(select(MkaGoalSnapshot).where(MkaGoalSnapshot.program_id == program.id))).scalars().all()
    assert after and all(r.scores_recorded and r.scored_count == 3 and r.score_sum == 210.0 for r in after)
