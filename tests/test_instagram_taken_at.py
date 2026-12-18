"""Regression: Instagram taken_at strings must yield real dates or nothing."""

from lib import instagram


def test_unix_second_string_is_dated():
    assert instagram._parse_date({"taken_at": "1750000000"}) == "2025-06-15"


def test_non_iso_text_is_not_sliced_into_a_fake_date():
    assert instagram._parse_date({"taken_at": "12 Jan 2026"}) is None


def test_iso_string_is_unchanged():
    assert instagram._parse_date({"taken_at": "2026-02-26T16:00:00.000Z"}) == "2026-02-26"


def test_numeric_taken_at_is_unchanged():
    assert instagram._parse_date({"taken_at": 1750000000}) == "2025-06-15"
