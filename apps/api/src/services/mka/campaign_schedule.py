"""MKA fork: course campaign schedule rules (pure date functions)."""

from datetime import date, timedelta
from typing import Optional

from src.db.mka_campaigns import SCHEDULES

_TUESDAY, _FRIDAY = 1, 4  # date.weekday()


def _sends_on(schedule: str, day: date, left: int) -> bool:
    """Whether a day after the launch sends, ``left`` days before the due date."""
    if schedule == "ramp":
        if left > 10:
            return day.weekday() in (_TUESDAY, _FRIDAY)
        return left in (10, 8, 6) or left <= 4
    if schedule == "weekly":
        return day.weekday() == _TUESDAY or left <= 1
    return False  # once


def schedule_days(schedule: str, launched_on: date, due_on: date) -> list[date]:
    """Send days from the launch day through the due date; the launch day always sends."""
    if schedule not in SCHEDULES:
        raise ValueError(f"unknown schedule: {schedule!r}")
    span = (due_on - launched_on).days
    days = (launched_on + timedelta(days=offset) for offset in range(span + 1))
    return [day for day in days if day == launched_on or _sends_on(schedule, day, (due_on - day).days)]


def current_slot(schedule: str, launched_on: date, due_dates: list[date], today: date) -> Optional[date]:
    """Latest send day up to ``today``, paced by the nearest due date not yet past.

    None before the launch day and once every due date has passed.
    """
    if schedule not in SCHEDULES:
        raise ValueError(f"unknown schedule: {schedule!r}")
    upcoming = [d for d in due_dates if d >= today]
    if not upcoming:
        return None
    return max((d for d in schedule_days(schedule, launched_on, min(upcoming)) if d <= today), default=None)


def is_due(slot: Optional[date], covered_on: Optional[date]) -> bool:
    """A slot is due until the person has been covered on or after it."""
    return slot is not None and (covered_on is None or covered_on < slot)
