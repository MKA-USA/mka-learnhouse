"""MKA fork: department goal programs service (Task 3). Synthetic data only."""

from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlmodel import select

from src.db.courses.activities import Activity
from src.db.mka_goals import MkaGoalMilestone, MkaGoalProgram, MkaGoalTarget
from src.db.mka_member import MkaMemberCourse
from src.services.mka import goals_programs as gp
from src.services.mka.compliance_scope import Scope
from src.tests.routers.mka_compliance_world import add_course

TODAY = date(2026, 12, 17)
TERM = "2026-27"
ALL = lambda org: Scope("all", org.id, "admin_role", 1)  # noqa: E731
TOKEN = lambda org: Scope("all", org.id, "token")  # noqa: E731
DEPT = lambda org, v="Tarbiyyat": Scope("filtered", org.id, "attribute_filter", 7, filter_field="department", filter_value=v)  # noqa: E731
REGION = lambda org: Scope("filtered", org.id, "attribute_filter", 8, filter_field="region", filter_value="Gulf")  # noqa: E731


async def member_course(db, org, cid, department="Tarbiyyat", n=2):
    ids = await add_course(db, org.id, cid, f"course_g{cid}", f"Course {cid}", n, base=cid * 100)
    db.add(MkaMemberCourse(org_id=org.id, course_id=cid, department=department))
    await db.commit()
    return ids


async def make(db, org, cids=(1,), **kw):
    return await gp.create_program(
        db, ALL(org), department=kw.get("department", "Tarbiyyat"), term=TERM, name=kw.get("name", "P"), objective=None,
        course_ids=list(cids),
    )


async def test_ensure_default_programs_idempotent(db, org):
    await member_course(db, org, 1)
    await member_course(db, org, 2)
    assert await gp.ensure_default_programs(db, org.id, TODAY) == 2
    assert await gp.ensure_default_programs(db, org.id, TODAY) == 0
    programs = (await db.execute(select(MkaGoalProgram))).scalars().all()
    assert {(p.name, p.auto, p.term) for p in programs} == {("Course 1", True, TERM), ("Course 2", True, TERM)}


async def test_ensure_default_skips_courses_without_department_or_already_covered(db, org):
    await member_course(db, org, 1)
    await member_course(db, org, 2, department=None)
    await make(db, org, (1,))
    assert await gp.ensure_default_programs(db, org.id, TODAY) == 0


async def test_program_lessons_order_across_courses(db, org):
    a = await member_course(db, org, 1)
    b = await member_course(db, org, 2)
    program = await make(db, org, (2, 1))  # position order, not course id order
    lessons = await gp.program_lessons(db, program)
    assert [x["index"] for x in lessons] == [0, 1, 2, 3]
    assert [x["activity_id"] for x in lessons] == b + a
    assert [x["course_id"] for x in lessons] == [2, 2, 1, 1]


async def test_milestone_prefix_and_invalid_anchor(db, org):
    ids = await member_course(db, org, 1, n=3)
    program = await make(db, org)
    m = await gp.add_milestone(db, ALL(org), program, name="Half", anchor_activity_id=ids[1])
    assert gp.milestone_prefix(await gp.program_lessons(db, program), m) == ids[:2]
    act = await db.get(Activity, ids[1])
    act.published = False
    db.add(act)
    await db.commit()
    assert gp.milestone_prefix(await gp.program_lessons(db, program), m) is None


async def test_add_milestone_rejects_foreign_anchor_and_eleventh(db, org):
    ids = await member_course(db, org, 1, n=2)
    other = await member_course(db, org, 2, n=1)
    program = await make(db, org)
    with pytest.raises(HTTPException) as e:
        await gp.add_milestone(db, ALL(org), program, name="x", anchor_activity_id=other[0])
    assert e.value.status_code == 422
    for i in range(10):
        await gp.add_milestone(db, ALL(org), program, name=f"m{i}", anchor_activity_id=ids[0])
    with pytest.raises(HTTPException) as e:
        await gp.add_milestone(db, ALL(org), program, name="11th", anchor_activity_id=ids[0])
    assert e.value.status_code == 422


async def test_milestone_rename_and_delete(db, org):
    ids = await member_course(db, org, 1)
    program = await make(db, org)
    m = await gp.add_milestone(db, ALL(org), program, name="A", anchor_activity_id=ids[0])
    assert (await gp.rename_milestone(db, ALL(org), program, m.id, "B")).name == "B"
    await gp.delete_milestone(db, ALL(org), program, m.id)
    assert await gp.list_milestones(db, program) == []


async def test_dept_viewer_cannot_read_other_department(db, org):
    await member_course(db, org, 1, department="Tarbiyyat")
    program = await make(db, org)
    with pytest.raises(HTTPException) as e:
        await gp.get_program(db, DEPT(org, "Talim"), program.program_uuid)
    assert (e.value.status_code, e.value.detail) == (403, "Not allowed")
    assert (await gp.get_program(db, DEPT(org, "tarbiyyat"), program.program_uuid)).id == program.id
    assert await gp.list_programs(db, DEPT(org, "Talim"), None, TERM) == []


async def test_unknown_uuid_same_403(db, org):
    with pytest.raises(HTTPException) as e:
        await gp.get_program(db, ALL(org), "goalprog_missing")
    assert (e.value.status_code, e.value.detail) == (403, "Not allowed")


async def test_region_viewer_reads_but_cannot_write(db, org):
    await member_course(db, org, 1)
    program = await make(db, org)
    assert (await gp.get_program(db, REGION(org), program.program_uuid)).id == program.id
    assert len(await gp.list_programs(db, REGION(org), None, TERM)) == 1
    assert gp.can_write(REGION(org), "Tarbiyyat") is False
    with pytest.raises(HTTPException) as e:
        await gp.update_program(db, REGION(org), program, name="x")
    assert (e.value.status_code, e.value.detail) == (403, "Not allowed")


async def test_token_scope_cannot_write(db, org):
    await member_course(db, org, 1)
    program = await make(db, org)
    assert gp.can_read(TOKEN(org), program) is True and gp.can_write(TOKEN(org), "Tarbiyyat") is False
    with pytest.raises(HTTPException) as e:
        await gp.delete_program(db, TOKEN(org), program)
    assert e.value.status_code == 403


async def test_own_and_none_cannot_read(db, org):
    await member_course(db, org, 1)
    program = await make(db, org)
    for kind in ("own", "none"):
        assert gp.can_read(Scope(kind, org.id, "author", 5), program) is False


async def test_dept_viewer_can_write_own_department_only(db, org):
    await member_course(db, org, 1)
    assert gp.can_write(DEPT(org), "tarbiyyat") is True
    assert gp.can_write(DEPT(org), "Talim") is False
    created = await gp.create_program(db, DEPT(org), department="Tarbiyyat", term=TERM, name="Mine", objective="o", course_ids=[1])
    assert created.created_by == 7
    with pytest.raises(HTTPException) as e:
        await gp.create_program(db, DEPT(org), department="Talim", term=TERM, name="X", objective=None, course_ids=[1])
    assert e.value.status_code == 403


async def test_create_rejects_course_of_other_department(db, org):
    await member_course(db, org, 1, department="Talim")
    with pytest.raises(HTTPException) as e:
        await make(db, org, (1,))
    assert e.value.status_code == 422


async def test_create_validation_422s(db, org):
    await member_course(db, org, 1)
    await add_course(db, org.id, 9, "course_g9", "Loose", 1, base=900)  # a course that is not member-wide
    for kwargs in (
        dict(course_ids=[]), dict(course_ids=[9]), dict(department="  "), dict(term="2026-28"), dict(term="bad"), dict(name=" "),
    ):
        args = dict(department="Tarbiyyat", term=TERM, name="P", objective=None, course_ids=[1]) | kwargs
        with pytest.raises(HTTPException) as e:
            await gp.create_program(db, ALL(org), **args)
        assert e.value.status_code == 422, kwargs


async def test_update_program_replaces_courses_and_survives_member_course_recreate(db, org):
    await member_course(db, org, 1)
    await member_course(db, org, 2)
    program = await make(db, org, (1,))
    program = await gp.update_program(db, ALL(org), program, name="Renamed", objective="obj", course_ids=[2, 1])
    assert (program.name, program.objective) == ("Renamed", "obj")
    assert await gp.program_course_ids(db, program) == [2, 1]
    # the member-courses PUT deletes and re-creates MkaMemberCourse rows: the program link must not change
    for row in (await db.execute(select(MkaMemberCourse))).scalars().all():
        await db.delete(row)
    await db.commit()
    assert await gp.program_course_ids(db, program) == [2, 1]


async def test_delete_program_removes_children(db, org):
    ids = await member_course(db, org, 1)
    program = await make(db, org)
    m = await gp.add_milestone(db, ALL(org), program, name="A", anchor_activity_id=ids[0])
    db.add(MkaGoalTarget(program_id=program.id, quarter=1, metric="M1", milestone_id=m.id, target_value=1.0, updated_at="x"))
    await db.commit()
    await gp.delete_program(db, ALL(org), program)
    assert (await db.execute(select(MkaGoalProgram))).scalars().all() == []
    assert (await db.execute(select(MkaGoalMilestone))).scalars().all() == []
    assert (await db.execute(select(MkaGoalTarget))).scalars().all() == []


async def test_copy_to_next_term_copies_milestones_not_targets(db, org):
    ids = await member_course(db, org, 1)
    program = await make(db, org)
    m = await gp.add_milestone(db, ALL(org), program, name="A", anchor_activity_id=ids[0])
    db.add(MkaGoalTarget(program_id=program.id, quarter=1, metric="M1", milestone_id=m.id, target_value=1.0, updated_at="x"))
    await db.commit()
    copy = await gp.copy_to_next_term(db, ALL(org), program)
    assert copy.term == "2027-28" and copy.id != program.id and copy.name == program.name
    assert await gp.program_course_ids(db, copy) == [1]
    copied = await gp.list_milestones(db, copy)
    assert [(x.name, x.anchor_activity_id) for x in copied] == [("A", ids[0])]
    targets = (await db.execute(select(MkaGoalTarget).where(MkaGoalTarget.program_id == copy.id))).scalars().all()
    assert targets == []
    with pytest.raises(HTTPException) as e:
        await gp.copy_to_next_term(db, ALL(org), program)
    assert e.value.status_code == 409


# --- final review fixes (I2) ---------------------------------------------------------------------------------------


async def test_update_keeps_a_course_that_stopped_being_member_wide(db, org):
    await member_course(db, org, 1)
    await member_course(db, org, 2)
    program = await make(db, org, (1, 2))
    await db.execute(delete(MkaMemberCourse).where(MkaMemberCourse.course_id == 1))  # course 1 leaves the member-wide list
    await db.commit()
    updated = await gp.update_program(db, ALL(org), program, course_ids=[2, 1])  # reorder only: no 422
    assert await gp.program_course_ids(db, updated) == [2, 1]
    # it may also be removed, but a NEW non-member-wide course is still refused
    await gp.update_program(db, ALL(org), program, course_ids=[2])
    with pytest.raises(HTTPException) as e:
        await gp.update_program(db, ALL(org), program, course_ids=[2, 1])  # 1 is new to the program again
    assert e.value.status_code == 422
