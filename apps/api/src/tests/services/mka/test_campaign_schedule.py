"""MKA fork: course campaign schedule rules."""

from datetime import date as D
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from src.db.mka_campaigns import SCHEDULES
from src.services.mka.campaign_schedule import (
    DAILY_RUN_UTC_HOUR,
    current_slot,
    is_due,
    next_day,
    next_email_day,
    next_run_day,
    schedule_days,
)


def test_ramp():
    assert schedule_days("ramp", D(2027, 1, 12), D(2027, 1, 31)) == [
        D(2027, 1, d) for d in (12, 15, 19, 21, 23, 25, 27, 28, 29, 30, 31)
    ]


def test_weekly():
    assert schedule_days("weekly", D(2027, 1, 7), D(2027, 1, 31)) == [
        D(2027, 1, d) for d in (7, 12, 19, 26, 30, 31)
    ]


def test_once():
    assert schedule_days("once", D(2027, 1, 7), D(2027, 1, 31)) == [D(2027, 1, 7)]


@pytest.mark.parametrize("schedule", SCHEDULES)
def test_no_days_after_the_due_date(schedule):
    assert schedule_days(schedule, D(2027, 2, 1), D(2027, 1, 31)) == []


def test_unknown_schedule_is_rejected():
    with pytest.raises(ValueError):
        schedule_days("daily", D(2027, 1, 7), D(2027, 1, 31))
    with pytest.raises(ValueError):
        current_slot("daily", D(2027, 1, 7), [], D(2027, 1, 7))


def test_overdue_course_does_not_set_the_pace():
    assert current_slot("ramp", D(2027, 1, 12), [D(2027, 1, 20), D(2027, 2, 28)], D(2027, 1, 24)) == D(2027, 1, 22)


def test_stops_after_last_due_date():
    assert current_slot("ramp", D(2027, 1, 12), [D(2027, 1, 31)], D(2027, 2, 1)) is None


def test_due_date_itself_still_sends():
    assert current_slot("ramp", D(2027, 1, 12), [D(2027, 1, 31)], D(2027, 1, 31)) == D(2027, 1, 31)


def test_no_slot_before_launch():
    assert current_slot("ramp", D(2027, 1, 12), [D(2027, 1, 31)], D(2027, 1, 11)) is None


def test_catch_up_is_one_email():
    slot = current_slot("ramp", D(2027, 1, 12), [D(2027, 1, 31)], D(2027, 1, 20))
    assert slot == D(2027, 1, 19) and is_due(slot, D(2027, 1, 12)) and not is_due(slot, D(2027, 1, 20))


def test_is_due():
    assert is_due(D(2027, 1, 19), None)
    assert not is_due(D(2027, 1, 19), D(2027, 1, 19))
    assert not is_due(None, None)


@pytest.mark.parametrize("schedule", ["ramp", "weekly", "once"])
def test_far_due_date_is_cheap_and_cannot_overflow(schedule):
    launched, today = D(2027, 1, 1), D(2027, 1, 20)
    slot = current_slot(schedule, launched, [D.max], today)
    assert slot == {"ramp": D(2027, 1, 19), "weekly": D(2027, 1, 19), "once": launched}[schedule]
    got = next_day(schedule, launched, [D.max], today)
    assert got == {"ramp": D(2027, 1, 22), "weekly": D(2027, 1, 26), "once": None}[schedule]
    assert next_day(schedule, D.max, [D.max], today) == D.max


@pytest.mark.parametrize("schedule", ["ramp", "weekly", "once"])
def test_next_day_agrees_with_the_day_list(schedule):
    launched, dues = D(2027, 1, 5), [D(2027, 1, 12), D(2027, 3, 2)]
    every = schedule_days(schedule, launched, dues[0])
    every += [d for d in schedule_days(schedule, launched, dues[1]) if d > dues[0]]
    for offset in range(70):
        start = D(2027, 1, 1) + timedelta(days=offset)
        assert next_day(schedule, launched, dues, start) == next((d for d in every if d >= start), None), start


NY = ZoneInfo("America/New_York")


@pytest.mark.parametrize("now, day", [
    (datetime(2027, 1, 5, 12, 59), D(2027, 1, 5)),
    (datetime(2027, 1, 5, 13, 0), D(2027, 1, 6)),
    (datetime(2027, 1, 6, 2, 0), D(2027, 1, 6)),  # 21:00 on the 5th in New York
    (datetime(2027, 7, 5, 12, 59), D(2027, 7, 5)),
    (datetime(2027, 7, 5, 13, 1), D(2027, 7, 6)),
])
def test_next_run_day(now, day):
    assert DAILY_RUN_UTC_HOUR == 13
    assert next_run_day(now.replace(tzinfo=timezone.utc), NY) == day


def email_day(schedule, launched, today, start, people, dues=(D(2027, 1, 31),)):
    return next_email_day(schedule, launched, list(dues), today, start, people)


def test_next_email_day():
    tue, wed, thu = D(2027, 1, 5), D(2027, 1, 6), D(2027, 1, 7)
    assert email_day("once", tue, tue, tue, [(None, False)]) == tue
    assert email_day("once", tue, tue, wed, [(None, False)]) == wed  # launched after today's run
    assert email_day("once", tue, tue, wed, [(tue, True)]) is None
    assert email_day("weekly", wed, wed, thu, [(None, False)]) == thu
    assert email_day("weekly", wed, thu, D(2027, 1, 8), [(thu, True)]) == D(2027, 1, 12)
    # one person is enough
    assert email_day("once", tue, tue, wed, [(tue, True), (None, False)]) == wed
    assert email_day("weekly", tue, tue, tue, []) is None  # nobody owes anything
    assert email_day("weekly", tue, D(2027, 2, 1), D(2027, 2, 1), [(None, False)]) is None


def test_a_person_mailed_by_another_campaign_today_is_caught_up_tomorrow():
    tue, wed = D(2027, 1, 5), D(2027, 1, 6)
    assert email_day("once", tue, tue, tue, [(None, True)]) == wed
    assert email_day("weekly", tue, tue, tue, [(None, True)]) == wed
    assert email_day("once", tue, tue, tue, [(None, True)], dues=[tue]) is None  # the last due date: no tomorrow
