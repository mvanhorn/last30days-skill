"""A person run ranks at most two Amazon product clusters, after everything else."""

from __future__ import annotations

from unittest.mock import patch

from lib import pipeline, schema


def _cluster(cid, sources, score):
    return schema.Cluster(cid, cid, [cid], [cid], list(sources), score)


def test_amazon_clusters_are_capped_and_ranked_last():
    clusters = [
        _cluster("a1", ["amazon"], 64), _cluster("a2", ["amazon"], 63),
        _cluster("a3", ["amazon"], 62), _cluster("y1", ["youtube"], 56),
        _cluster("r1", ["reddit"], 30), _cluster("mix", ["amazon", "reddit"], 29),
    ]
    capped = pipeline._cap_person_amazon_clusters(clusters)
    assert [c.cluster_id for c in capped] == ["y1", "r1", "mix", "a1", "a2"]
    assert pipeline.PERSON_AMAZON_CLUSTER_CAP == 2


def test_no_amazon_leaves_clusters_unchanged():
    clusters = [_cluster("y1", ["youtube"], 56), _cluster("r1", ["reddit"], 30)]
    assert pipeline._cap_person_amazon_clusters(clusters) is clusters


def _run(person_run):
    """Run the pipeline with two seeded clusters lists and report the result."""
    clusters = [_cluster(f"a{i}", ["amazon"], 60 - i) for i in range(4)] + [
        _cluster("y1", ["youtube"], 40),
    ]
    plan = {
        "intent": "research", "freshness_mode": "balanced_recent", "cluster_mode": "topic",
        "subqueries": [
            {"label": "primary", "search_query": "Weber grill", "ranking_query": "Weber grill?",
             "sources": ["grounding"]},
        ],
    }
    config = {}
    if person_run:
        from lib import person

        config["_person"] = person.PersonContext(
            full_name="Dana Okafor", employer_name="Northwind Freight",
            anchors=["Northwind Freight"], linkedin_status="no key",
        )
        plan["subqueries"][0]["search_query"] = "Dana Okafor Northwind Freight"
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})), \
            patch.object(pipeline, "_retry_thin_sources"), \
            patch.object(pipeline, "diversify_clusters", return_value=clusters):
        report = pipeline.run(
            topic="Dana Okafor" if person_run else "Weber grill", config=config,
            depth="default", requested_sources=["grounding"], web_backend="brave",
            external_plan=plan,
        )
    return [c.cluster_id for c in report.clusters]


def test_person_run_report_caps_amazon_clusters():
    assert _run(person_run=True) == ["y1", "a0", "a1"]


def test_non_person_run_keeps_every_amazon_cluster():
    assert _run(person_run=False) == ["a0", "a1", "a2", "a3", "y1"]
