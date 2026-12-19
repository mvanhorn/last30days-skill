"""An explicit plan can require recent evidence for a how-to topic."""

from unittest.mock import patch

from lib import pipeline


def test_explicit_how_to_plan_keeps_strict_recency_for_retrieval():
    plan = {
        "intent": "how_to",
        "freshness_mode": "strict_recent",
        "cluster_mode": "workflow",
        "subqueries": [{
            "search_query": "SQLite backup procedure",
            "ranking_query": "How do I back up SQLite safely?",
            "sources": ["youtube"],
        }],
    }
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic="how to back up SQLite",
            config={},
            depth="quick",
            requested_sources=["youtube"],
            mock=True,
            web_backend="none",
            external_plan=plan,
        )

    assert report.query_plan.freshness_mode == "strict_recent"
    assert retrieve.call_args_list
    assert {call.kwargs["freshness_mode"] for call in retrieve.call_args_list} == {"strict_recent"}
