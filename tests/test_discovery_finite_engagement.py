"""Regression tests for malformed discovery engagement counters."""

import json
import math
import sys

import pytest

from lib import discovery_handoff, normalize, pipeline, rerank, schema, v2ex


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


def test_discovery_ignores_unrepresentable_v2ex_count():
    raw = {"topics": [
        {"id": 1, "title": "SQLite backups", "created": "2026-11-24", "replies": 10**400},
        {"id": 2, "title": "SQLite backups improve", "created": "2026-11-24", "replies": 40},
    ]}
    items = normalize.normalize_source_items(
        "v2ex", v2ex.parse_v2ex_response(raw), "2026-11-15", "2026-11-24",
    )
    assert rerank.discovery_engagement_for_items(items) == 40
    assert rerank.discovery_velocity_score(items, as_of_date="2026-11-24") == 60


def test_discovery_totals_and_judge_weight_saturate_on_overflow():
    large_count = sys.float_info.max * 0.75
    items = normalize.normalize_source_items(
        "hackernews",
        [{
            "title": "SQLite backup",
            "url": "https://example.com/sqlite",
            "date": "2026-11-24",
            "engagement": {"points": large_count, "comments": large_count},
        }],
        "2026-11-15",
        "2026-11-24",
    )
    assert rerank.discovery_engagement_total(items[0]) == sys.float_info.max
    assert rerank.discovery_engagement_for_items(items * 2) == sys.float_info.max
    assert rerank.engagement_velocity_score(items[0], as_of_date="2026-11-24") == sys.float_info.max
    score = rerank.discovery_velocity_score(items * 2, as_of_date="2026-11-24")
    assert score == sys.float_info.max
    assert rerank.judge_blended_score(score, 100) == sys.float_info.max


@pytest.mark.parametrize(("residual", "qualifies"), [(0, False), (250, True)])
def test_discovery_cancels_signed_interactions_in_any_order(residual, qualifies):
    limit = sys.float_info.max
    items = normalize.normalize_source_items(
        "hackernews",
        [
            {
                "title": "SQLite backup",
                "url": f"https://example.com/sqlite/{index}",
                "date": "2026-11-24",
                "engagement": {"points": count},
            }
            for index, count in enumerate((limit, limit, -limit, -limit, residual))
        ],
        "2026-11-15",
        "2026-11-24",
    )
    orders = (items, [items[0], items[2], items[3], items[4], items[1]])
    for ordered in orders:
        assert rerank.discovery_engagement_for_items(ordered) == residual
        assert pipeline._discovery_engagement(ordered) == {"hackernews": {"points": residual}}
        nomination = pipeline.Nomination("SQLite backup", 1.0, ordered)
        survivors, _, _ = pipeline._floor_survivor_records(
            [pipeline.EnrichedTopic(nomination, None)], to_date="2026-11-24", topic_limit=1,
        )
        assert bool(survivors) is qualifies


def test_discovery_weights_old_items_before_clamping():
    counts = [sys.float_info.max * 0.75, sys.float_info.max * 0.625]
    items = normalize.normalize_source_items(
        "hackernews",
        [
            {
                "title": "SQLite backup",
                "url": f"https://example.com/sqlite/{index}",
                "date": "2026-11-09",
                "engagement": {"points": count, "comments": count},
            }
            for index, count in enumerate(counts)
        ],
        "2026-11-01",
        "2026-11-24",
    )
    assert [rerank.discovery_velocity_score([item], as_of_date="2026-11-24") for item in items] == [
        count * 0.5 for count in counts
    ]


def test_discovery_sweep_keeps_valid_evidence_in_report_and_handoff(monkeypatch, tmp_path):
    points = sys.float_info.max * 0.75

    def mock_listings(source, domain, to_date):
        return [{
            "title": "SQLite adds concurrent backups",
            "url": "https://example.com/sqlite",
            "date": to_date,
            "engagement": {"points": points, "comments": float("nan")},
        }]

    monkeypatch.setattr(pipeline, "_mock_discovery_items", mock_listings)
    discover_kwargs = {
        "domain": "SQLite",
        "config": {},
        "requested_sources": ["hackernews"],
        "mock": True,
        "as_of_date": "2026-11-24",
    }
    report = pipeline.run_discover(**discover_kwargs)
    topic, = report.topics
    assert math.isfinite(topic.velocity_score)
    assert topic.engagement_by_source == {"hackernews": {"points": points}}
    json.dumps(schema.to_dict(report), allow_nan=False)

    result = pipeline.run_discover_nominate(**discover_kwargs)
    entries = [
        discovery_handoff.PoolEntry(nomination, cluster_id, nomination.name, nomination.junk_shape)
        for nomination, cluster_id in result.pool
    ]
    discovery_handoff.write_nominations_bundle(
        entries,
        domain=result.plan.domain,
        tier="shallow",
        from_date=result.from_date,
        to_date=result.to_date,
        lookback_days=30,
        enrichment_source_boundary=None,
        requested_sources=["hackernews"],
        mock=True,
        save_dir=tmp_path,
    )
    bundle = discovery_handoff.read_nominations_bundle(save_dir=tmp_path)
    entry, = bundle.nominations
    assert math.isfinite(entry.nomination.seed_score)
    assert entry.nomination.items[0].engagement == {"points": points}


@pytest.mark.parametrize(
    ("ranked_signal", "junk_shape", "qualifies"),
    [(0.2, False, True), (1 / 6, False, False), (0.2, True, False), (float("inf"), False, False)],
)
def test_discovery_floor_keeps_top_five_trendshift_exception(ranked_signal, junk_shape, qualifies):
    assert rerank.passes_discovery_floor(
        source_count=1, engagement_total=0, item_count=1, junk_shape=junk_shape,
        ranked_listing_signal=ranked_signal,
    ) is qualifies
