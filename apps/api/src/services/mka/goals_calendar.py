"""MKA fork: term calendar helpers for the Nov 1 – Oct 31 goal year."""

from __future__ import annotations

import re
from datetime import date, timedelta

_TERM_RE = re.compile(r"([0-9]{4})-([0-9]{2})")


def parse_term(s: str) -> str:
    """Return the normalized term string or raise ValueError."""
    m = _TERM_RE.fullmatch(s)
    if not m:
        raise ValueError(f"invalid term format: {s!r}")
    year = int(m.group(1))
    tail = int(m.group(2))
    if tail != (year + 1) % 100:
        raise ValueError(f"term suffix mismatch: {s!r}")
    return s


def term_of(d: date) -> str:
    """Return the term string (e.g. '2026-27') that contains *d*."""
    if d.month >= 11:
        start = d.year
    else:
        start = d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def term_bounds(term: str) -> tuple[date, date]:
    """Return (Nov 1, Oct 31) for the given term."""
    t = parse_term(term)
    year = int(t[:4])
    return date(year, 11, 1), date(year + 1, 10, 31)


def quarter_ends(term: str) -> list[date]:
    """Return the four quarter-end dates for the term's second year."""
    t = parse_term(term)
    y2 = int(t[:4]) + 1
    return [date(y2, 1, 31), date(y2, 4, 30), date(y2, 7, 31), date(y2, 10, 31)]


def quarter_of(d: date) -> tuple[str, int]:
    """Return (term, quarter_number) for the given date."""
    term = term_of(d)
    m = d.month
    if m >= 11 or m == 1:
        q = 1
    elif m <= 4:
        q = 2
    elif m <= 7:
        q = 3
    else:
        q = 4
    return term, q


def cutoff(as_of: date) -> str:
    """Return an exclusive upper-bound timestamp string for the day after *as_of*."""
    return f"{as_of + timedelta(days=1)} 00:00:00"


def next_term(term: str) -> str:
    """Return the term string that follows *term*."""
    t = parse_term(term)
    year = int(t[:4]) + 1
    return f"{year}-{(year + 1) % 100:02d}"
