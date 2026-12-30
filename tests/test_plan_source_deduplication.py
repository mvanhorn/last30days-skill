"""One search per source and subquery, even if the plan repeats a source."""

from collections import Counter
from unittest.mock import patch

from lib import pipeline


def test_external_plan_deduplicates_sources_without_losing_distinct_queries():
    plan = {
        "intent": "opinion",
        "freshness_mode": "balanced_recent",
        "cluster_mode": "debate",
        "subqueries": [
            {
                "label": "backup",
                "search_query": "SQLite backup",
                "ranking_query": "SQLite backup reviews",
                "sources": ["hackernews", "youtube", "youtube", "hackernews"],
            },
            {
                "label": "restore",
                "search_query": "SQLite restore",
                "ranking_query": "SQLite restore reviews",
                "sources": ["youtube"],
            },
        ],
    }
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic="SQLite backups and recovery",
            config={},
            mock=True,
            web_backend="none",
            depth="default",
            requested_sources=["hackernews", "youtube"],
            external_plan=plan,
        )

    assert Counter(
        (call.kwargs["source"], call.kwargs["subquery"].search_query)
        for call in retrieve.call_args_list
        if call.kwargs["subquery"].label in {"backup", "restore"}
    ) == {
        ("hackernews", "SQLite backup"): 1,
        ("youtube", "SQLite backup"): 1,
        ("youtube", "SQLite restore"): 1,
    }
    assert [subquery.sources for subquery in report.query_plan.subqueries] == [
        ["hackernews", "youtube"],
        ["youtube"],
    ]
