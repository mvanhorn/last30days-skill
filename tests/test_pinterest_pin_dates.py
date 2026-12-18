"""Regression: Pinterest pins carry a created_at that was never read as a date."""

from unittest.mock import patch

from lib import pinterest


def _search(topic, pins, from_date="2026-05-01", to_date="2026-06-01"):
    with patch.object(pinterest.http, "get", return_value={"pins": pins}):
        return pinterest.search_pinterest(
            topic, from_date, to_date, depth="default", token="fake-token",
        )


def test_rfc2822_created_at_is_dated():
    items = pinterest._parse_items(
        [{"id": "1", "description": "vintage desk", "created_at": "Tue, 07 Jan 2025 18:23:09 +0000"}],
        "desk",
    )

    assert items[0]["date"] == "2025-01-07"


def test_iso_created_at_is_dated():
    items = pinterest._parse_items(
        [{"id": "2", "description": "standing desk", "created_at": "2026-05-02T10:00:00Z"}],
        "desk",
    )

    assert items[0]["date"] == "2026-05-02"


def test_search_drops_pins_outside_the_window_and_keeps_undated():
    result = _search(
        "desk",
        [
            {"id": "old", "description": "old pin", "created_at": "Tue, 07 Jan 2025 18:23:09 +0000"},
            {"id": "fresh", "description": "fresh pin", "created_at": "2026-05-02T10:00:00Z"},
            {"id": "undated", "description": "no date"},
        ],
    )

    assert [item["pin_id"] for item in result["items"]] == ["fresh", "undated"]
