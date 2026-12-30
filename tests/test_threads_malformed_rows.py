"""Regression: one non-dict Threads entry must not zero the whole source."""

from lib import threads


def test_non_dict_rows_are_skipped_not_fatal():
    items = threads._parse_items(
        [None, "oops", {"id": "1", "text": "hello threads", "like_count": 3}],
        "threads api",
    )

    assert len(items) == 1
    assert items[0]["id"] == "1"
    assert items[0]["engagement"]["likes"] == 3


def test_all_malformed_rows_yield_no_items():
    assert threads._parse_items([None, 7, "x"], "threads api") == []
