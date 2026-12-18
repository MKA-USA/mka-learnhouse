"""MKA fork: department goal targets and on-track status (Task 6). Synthetic data only."""

from datetime import date

import pytest
from fastapi import HTTPException

from src.db.courses.assignments import Assignment, GradingTypeEnum
from src.services.mka import goals_programs as gp
from src.services.mka.compliance_scope import Scope
from src.services.mka.goals_targets import TargetIn, get_targets, is_closed, put_targets, status
from src.tests.routers.mka_compliance_world import NOW, add_course
from src.db.mka_member import MkaMemberCourse

TERM = "2026-27"


def ALL(org):  # noqa: N802
    return Scope("all", org.id, "admin_role", 1)


def DEPT(org, v="Tarbiyyat"):  # noqa: N802
    return Scope("filtered", org.id, "attribute_filter", 7, filter_field="department", filter_value=v, )


async def _program(db, org, cid=1, n=4, department="Tarbiyyat"):
    ids = await add_course(db, org.id, cid, f"course_t{cid}", f"Course {cid}", n, base=cid * 100)
    db.add(MkaMemberCourse(org_id=org.id, course_id=cid, department=department))
    await db.commit()
    program = await gp.create_program(db, ALL(org), department=department, term=TERM, name="P", objective=None,
                                      course_ids=[cid])
    return ids, program


def T(quarter=1, metric="M2", value=50.0, milestone_id=None, assignment_id=None):  # noqa: N802
    return TargetIn(quarter=quarter, metric=metric, milestone_id=milestone_id, assignment_id=assignment_id, value=value)


# --- status --------------------------------------------------------------------------------------------------------


def test_status_after_quarter_end_behind():
    s = status(40, 30.0, quarter_end=date(2027, 1, 31), today=date(2027, 2, 5), term_start=date(2026, 11, 1), closed=True)
    assert s["state"] == "behind" and s["gap"] == -10.0 and s["pace"] is None
    ok = status(40, 40.0, quarter_end=date(2027, 1, 31), today=date(2027, 2, 5), term_start=date(2026, 11, 1), closed=True)
    assert ok["state"] == "on_track" and ok["gap"] == 0.0


def test_status_pace_mid_quarter():
    kw = dict(quarter_end=date(2027, 1, 31), today=date(2026, 12, 16), term_start=date(2026, 11, 1), closed=False)
    ahead = status(40, 25.0, **kw)
    assert round(ahead["pace"], 1) == 19.8 and ahead["state"] == "pace_ahead"
    assert status(40, 15.0, **kw)["state"] == "pace_behind"


def test_status_no_data_and_edges():
    kw = dict(quarter_end=date(2027, 1, 31), today=date(2026, 12, 16), term_start=date(2026, 11, 1), closed=False)
    s = status(40, None, **kw)
    assert s["state"] == "no_data" and s["gap"] is None
    before = status(40, 1.0, quarter_end=date(2027, 1, 31), today=date(2026, 10, 1), term_start=date(2026, 11, 1), closed=False)
    assert before["pace"] == 0.0 and before["state"] == "pace_ahead"
    degenerate = status(40, 10.0, quarter_end=date(2026, 11, 1), today=date(2026, 11, 1), term_start=date(2026, 11, 1), closed=False)
    assert degenerate["pace"] == 40.0 and degenerate["state"] == "pace_behind"


def test_is_closed_needs_the_day_evaluated_to_reach_quarter_end_and_that_day_to_be_over():
    qe = date(2027, 1, 31)
    assert is_closed(qe, qe, date(2027, 2, 1)) is True  # the quarter-end figure, once its day has fully passed
    assert is_closed(qe, qe, qe) is False  # the quarter-end day itself is still in progress: keep showing pace
    assert is_closed(date(2027, 1, 30), qe, date(2027, 2, 10)) is False  # evaluated before the end
    assert is_closed(date(2027, 2, 5), qe, date(2027, 2, 10)) is True


# --- put_targets ---------------------------------------------------------------------------------------------------


async def test_put_rejects_m1_without_milestone(db, org):
    _ids, program = await _program(db, org)
    with pytest.raises(HTTPException) as e:
        await put_targets(db, ALL(org), program, [T(metric="M1", value=50)])
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        await put_targets(db, ALL(org), program, [T(metric="M1", value=50, milestone_id=99999)])
    assert e.value.status_code == 422


async def test_dept_head_other_department_403(db, org):
    _ids, program = await _program(db, org)
    with pytest.raises(HTTPException) as e:
        await put_targets(db, DEPT(org, "Tabligh"), program, [T()])
    assert e.value.status_code == 403 and e.value.detail == "Not allowed"
    out = await put_targets(db, DEPT(org), program, [T()])
    assert len(out) == 1 and out[0].updated_by == 7


async def test_put_replaces_set(db, org):
    ids, program = await _program(db, org)
    m = await gp.add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    await put_targets(db, ALL(org), program, [T(quarter=1, metric="M2"), T(quarter=2, metric="M1", milestone_id=m.id)])
    assert len(await get_targets(db, program)) == 2
    await put_targets(db, ALL(org), program, [T(quarter=3, metric="M3", value=10)])
    rows = await get_targets(db, program)
    assert [(r.quarter, r.metric, r.target_value) for r in rows] == [(3, "M3", 10.0)]
    assert rows[0].updated_by == 1 and rows[0].updated_at


async def test_value_quarter_and_duplicate_validation(db, org):
    _ids, program = await _program(db, org)
    for bad in (T(quarter=0), T(quarter=5), T(metric="M9"), T(value=101), T(value=-1), T(metric="M3", value=-1),
                T(value=float("nan")), T(metric="M2", milestone_id=1)):
        with pytest.raises(HTTPException) as e:
            await put_targets(db, ALL(org), program, [bad])
        assert e.value.status_code == 422, bad
    with pytest.raises(HTTPException) as e:
        await put_targets(db, ALL(org), program, [T(), T(value=60)])
    assert e.value.status_code == 422
    # M3 may exceed 100
    assert len(await put_targets(db, ALL(org), program, [T(metric="M3", value=500)])) == 1


async def test_m5p_requires_valid_assessment(db, org):
    ids, program = await _program(db, org)
    other_ids = await add_course(db, org.id, 9, "course_other", "Other", 1, base=900)

    def asg(i, cid, aid, ungraded):
        return Assignment(id=i, title="A", description="d", grading_type=GradingTypeEnum.PERCENTAGE, org_id=org.id,
                          course_id=cid, chapter_id=1, activity_id=aid, assignment_uuid=f"asg_{i}",
                          ungraded=ungraded, creation_date=NOW, update_date=NOW)

    db.add_all([asg(701, 1, ids[0], False), asg(702, 9, other_ids[0], False), asg(703, 1, ids[0], True)])
    await db.commit()
    for bad in (None, 702, 703, 9999):
        with pytest.raises(HTTPException) as e:
            await put_targets(db, ALL(org), program, [T(metric="M5p", assignment_id=bad)])
        assert e.value.status_code == 422, bad
    out = await put_targets(db, ALL(org), program, [T(metric="M5p", assignment_id=701, value=80)])
    assert out[0].assignment_id == 701


# --- final review fixes (I3) ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("metric", ["M1", "M2", "M3", "M4", "M5"])
@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
async def test_non_finite_targets_are_rejected_for_every_metric(db, org, metric, bad):
    _ids, program = await _program(db, org)
    ms = await gp.add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=_ids[1]) if metric == "M1" else None
    item = T(metric=metric, value=bad, milestone_id=ms.id if ms else None)
    with pytest.raises(HTTPException) as e:
        await put_targets(db, ALL(org), program, [item])
    assert e.value.status_code == 422


async def test_target_set_is_capped_at_200_rows(db, org):
    _ids, program = await _program(db, org)
    # 4 quarters x M2/M3/M4/M5 = 16 distinct rows; pad with unique-looking rows to cross the cap without hitting duplicates
    items = [T(quarter=q, metric=m, value=1) for q in (1, 2, 3, 4) for m in ("M2", "M3", "M4", "M5")]
    assert len(await put_targets(db, ALL(org), program, items)) == 16
    too_many = [T(quarter=1, metric="M2", value=1)] * 201
    with pytest.raises(HTTPException) as e:
        await put_targets(db, ALL(org), program, too_many)
    assert e.value.status_code == 422 and "200" in e.value.detail
