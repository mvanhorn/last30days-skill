"""Regression tests for malformed discovery engagement counters."""

import pytest

from lib import normalize, rerank


@pytest.mark.parametrize("points", [float("nan"), float("inf"), float("-inf"), 10**400, True])
def test_discovery_uses_valid_counters_alongside_invalid_ones(points):
    item, = normalize.normalize_source_items(
        "hackernews",
        [{
            "title": "SQLite backup",
            "url": "https://example.com/sqlite",
            "date": "2026-11-24",
            "engagement": {"points": points, "comments": 40},
        }],
        "2026-11-15",
        "2026-11-24",
    )
    assert rerank.discovery_engagement_total(item) == 40
    assert rerank.engagement_velocity_score(item, as_of_date="2026-11-24") == 60


@pytest.mark.parametrize(
    ("engagement_total", "qualifies"),
    [(float("nan"), False), (float("inf"), False), (30.0, True)],
)
def test_discovery_floor_requires_finite_engagement(engagement_total, qualifies):
    assert rerank.passes_discovery_floor(
        source_count=2, engagement_total=engagement_total, item_count=2
    ) is qualifies
