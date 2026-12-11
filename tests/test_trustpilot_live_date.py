"""Regression: a live TrustScore record is dated today, not the window start."""

from lib import dates, trustpilot


def test_live_record_is_dated_today_not_yesterday():
    items = trustpilot.parse_trustpilot_response(
        {"results": [{"name": "Acme", "trustScore": 4.4, "reviewCount": 100}]},
        query="acme",
    )

    assert len(items) == 1
    today = dates.get_date_range(1)[1]
    yesterday = dates.get_date_range(1)[0]
    assert items[0]["date"] == today
    assert items[0]["date"] != yesterday


def test_cached_record_keeps_its_fetch_date():
    items = trustpilot.parse_trustpilot_response(
        {
            "results": [{
                "name": "Acme",
                "trustScore": 4.4,
                "reviewCount": 100,
                "_cache_label": "cached 2d ago",
                "_cache_date": "2026-11-20",
            }]
        },
        query="acme",
    )

    assert items[0]["date"] == "2026-11-20"
