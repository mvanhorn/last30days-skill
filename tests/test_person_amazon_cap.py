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


def _person_report():
    import dataclasses

    from tests.test_render_person_profile import _profile, _report

    report = _report(_profile())
    report.query_plan = dataclasses.replace(report.query_plan, person_run=True)
    news, listing = report.ranked_candidates[0], report.ranked_candidates[1]
    for candidate, source in ((news, "youtube"), (listing, "amazon")):
        candidate.source = source
        candidate.sources = [source]
        for item in candidate.source_items:
            item.source = source
    report.clusters = [
        schema.Cluster("cl-news", "Northwind Freight layoffs", [news.candidate_id],
                       [news.candidate_id], ["youtube"], 40.0),
        schema.Cluster("cl-amz", "Northwind cargo strap listing", [listing.candidate_id],
                       [listing.candidate_id], ["amazon"], 64.0),
    ]
    return report


def test_register_resort_keeps_amazon_last_in_a_person_report():
    from lib import render

    for register in ("exec", "dev", "creator"):
        rendered = render.render_compact(_person_report(), register=register)
        news = rendered.find("Northwind Freight layoffs")
        listing = rendered.find("Northwind cargo strap listing")
        assert -1 < news < listing, register


def _verify(end_date):
    from lib import person, person_linkedin

    ctx = person.build_person_context("Dana Okafor", employer="Northwind Freight:northwind.example")
    profile = {"current_roles": [], "history": [{
        "title": "Director of Operations", "company": "Northwind Freight",
        "start_date": "2021-03", "end_date": end_date,
    }]}
    return person_linkedin._verify(profile, ctx)


def test_ongoing_history_role_is_the_current_employer_not_a_past_one():
    assert _verify("Present").startswith("profile current employer matches Northwind Freight")


def test_role_that_ended_recently_is_a_recent_position():
    from datetime import date

    recent = date.today().replace(day=1)
    end = f"{recent.year}-{recent.month:02d}"
    assert _verify(end).startswith("profile recent position matches Northwind Freight")
