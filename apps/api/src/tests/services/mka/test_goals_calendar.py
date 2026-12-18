"""Tests for MKA goals calendar helpers."""

from datetime import date

import pytest

from src.services.mka.goals_calendar import (
    cutoff,
    next_term,
    parse_term,
    quarter_ends,
    quarter_of,
    term_bounds,
    term_of,
)


def test_term_of_november_start():
    assert term_of(date(2026, 11, 1)) == "2026-27"


def test_term_of_october_end():
    assert term_of(date(2027, 10, 31)) == "2026-27"


def test_term_of_mid_january():
    assert term_of(date(2027, 1, 15)) == "2026-27"


def test_quarter_ends():
    assert quarter_ends("2026-27") == [
        date(2027, 1, 31),
        date(2027, 4, 30),
        date(2027, 7, 31),
        date(2027, 10, 31),
    ]


def test_quarter_of_february():
    assert quarter_of(date(2027, 2, 1)) == ("2026-27", 2)


def test_cutoff_exclusive():
    assert cutoff(date(2027, 1, 31)) == "2027-02-01 00:00:00"


def test_next_term_crosses_century():
    assert next_term("2099-00") == "2100-01"


def test_parse_term_rejects_gap():
    with pytest.raises(ValueError):
        parse_term("2026-28")


def test_parse_term_rejects_garbage():
    with pytest.raises(ValueError):
        parse_term("bad")


def test_cutoff_string_comparison_with_microseconds():
    assert "2027-01-31 23:59:59.999999" < cutoff(date(2027, 1, 31))


def test_cutoff_string_comparison_without_microseconds():
    assert "2027-01-31 23:59:59" < cutoff(date(2027, 1, 31))


def test_term_bounds():
    assert term_bounds("2026-27") == (date(2026, 11, 1), date(2027, 10, 31))


def test_quarter_of_every_month():
    """January is Q1 (Nov-Jan), not Q2: every month maps to its MKA quarter."""
    expected = {11: 1, 12: 1, 1: 1, 2: 2, 3: 2, 4: 2, 5: 3, 6: 3, 7: 3, 8: 4, 9: 4, 10: 4}
    for month, quarter in expected.items():
        year = 2026 if month >= 11 else 2027
        assert quarter_of(date(year, month, 15)) == ("2026-27", quarter)


def test_parse_term_rejects_trailing_newline_and_unicode_digits():
    for bad in ("2026-27\n", "٢٠٢٦-٢٧", " 2026-27"):
        with pytest.raises(ValueError):
            parse_term(bad)
