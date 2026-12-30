"""Pipeline, planner, CLI, pre-finalization dedup, and drill dedup tests for podcasts."""

from __future__ import annotations

import sys
from unittest.mock import patch

import pytest

import last30days
from lib import env, fusion, health, pipeline, planner, podcasts, schema, youtube_yt


def test_clean_empty_podcast_search_reports_reason_without_failure():
    reason = "2 long-form videos checked; 0 matched topic/window"
    with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)), \
            patch.object(podcasts, "search_podcasts", return_value={"items": [], "meta": {"reason": reason}}):
        report = pipeline.run(
            topic="chip design", depth="quick", requested_sources=["podcasts"],
            config={}, web_backend="none",
        )
    assert "podcasts" not in report.errors_by_source
    assert report.source_status["podcasts"].state == schema.NO_RESULTS
    assert report.source_status["podcasts"].detail == reason


def test_caption_failure_with_no_survivors_is_not_clean_empty():
    with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)), \
            patch.object(podcasts, "search_podcasts", return_value={"items": [], "meta": {"partial_vtt": True}}):
        report = pipeline.run(
            topic="chip design", depth="quick", requested_sources=["podcasts"],
            config={}, web_backend="none",
        )
    assert report.source_status["podcasts"].state == health.ERROR
    assert "caption" in report.errors_by_source["podcasts"]


def test_partial_podcast_captions_keep_episodes():
    response = {"items": [{"title": "Episode"}], "meta": {"partial_vtt": True}}
    with patch.object(podcasts, "search_podcasts", return_value=response):
        items, artifact = pipeline._retrieve_stream_impl(
            topic="chips", source="podcasts", config={}, depth="quick",
            date_range=("2026-11-01", "2026-11-28"), runtime=None, mock=False,
            subquery=schema.SubQuery(label="primary", search_query="chips",
                                     ranking_query="chips", sources=["podcasts"]),
        )
    assert items == response["items"]
    assert artifact["_source_outcome"]["state"] == schema.PARTIAL


class TestAvailabilityAndExclusions:
    def test_podcasts_requires_ytdlp_not_scrapecreators(self):
        cfg = {"SCRAPECREATORS_API_KEY": "sc_dummy"}
        with patch.object(pipeline, "_resolve_ytdlp", return_value=(False, None)):
            avail = pipeline.available_sources(cfg)
        assert "youtube" in avail
        assert "podcasts" not in avail

        with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)):
            avail_ytdlp = pipeline.available_sources(cfg)
        assert "youtube" in avail_ytdlp
        assert "podcasts" in avail_ytdlp

    def test_exclude_youtube_also_excludes_podcasts_unless_explicitly_requested(self):
        cfg = {"EXCLUDE_SOURCES": "youtube"}
        with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)):
            avail_default = pipeline.available_sources(cfg)
            avail_explicit = pipeline.available_sources(cfg, requested_sources=["podcasts"])
        assert "youtube" not in avail_default
        assert "podcasts" not in avail_default
        assert "podcasts" in avail_explicit

    def test_exclude_podcast_singular_alias_disables_only_podcasts(self):
        cfg = {"EXCLUDE_SOURCES": "podcast"}
        assert "podcasts" in env.exclude_sources(cfg)
        with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)):
            avail = pipeline.available_sources(cfg)
        assert "youtube" in avail
        assert "podcasts" not in avail

    def test_search_alias_normalizes_podcast_singular(self):
        assert pipeline.normalize_requested_sources(["podcast"]) == ["podcasts"]

    def test_discovery_internal_flag_suppresses_podcasts_unless_requested(self):
        cfg = {"_suppress_podcasts_internal": True}
        with patch.object(pipeline, "_resolve_ytdlp", return_value=(True, None)):
            assert "podcasts" not in pipeline.available_sources(cfg)
            assert "podcasts" in pipeline.available_sources(cfg, requested_sources=["podcasts"])


class TestPlannerAndExternalPlan:
    def test_podcasts_backfilled_above_quick_and_omittable(self):
        assert "podcasts" in planner.HOST_PLAN_BACKFILL_SOURCES
        assert "podcasts" in planner.KNOWN_SOURCES

        raw_plan = {
            "intent": "concept",
            "freshness_mode": "balanced_recent",
            "cluster_mode": "story",
            "subqueries": [
                {"label": "primary", "search_query": "Apple", "ranking_query": "Apple", "sources": ["reddit", "youtube"]},
            ],
            "podcast_channels": ["@AcquiredFM", "lexfridman"],
        }
        planner.validate_external_plan(raw_plan)
        plan = planner._sanitize_plan(raw_plan, "Apple", ["reddit", "youtube", "podcasts"], requested_sources=None, depth="default")
        assert plan.podcast_channels == ["@AcquiredFM", "@lexfridman"]

        # Quick mode caps at 2 sources and keeps podcasts out of top-2 priority.
        quick_plan = planner.plan_query(
            topic="Apple",
            available_sources=["reddit", "hackernews", "youtube", "podcasts"],
            requested_sources=None,
            depth="quick",
            provider=None,
            model=None,
        )
        assert "podcasts" not in quick_plan.subqueries[0].sources

        # Invalid podcast_channels rejected by validate_external_plan.
        bad_plan = dict(raw_plan, podcast_channels=["--exec=evil"])
        with pytest.raises(ValueError, match="podcast_channels"):
            planner.validate_external_plan(bad_plan)

        # >3 podcast_channels rejected.
        too_many = dict(raw_plan, podcast_channels=["@a", "@b", "@c", "@d"])
        with pytest.raises(ValueError, match="at most 3"):
            planner.validate_external_plan(too_many)

        # omit_sources accepts podcasts cleanly.
        omit_plan = dict(raw_plan, omit_sources=["podcasts"])
        planner.validate_external_plan(omit_plan)


class TestCrossSourcePreFinalizationAndDrillDedup:
    def test_pre_finalization_dedup_promotes_to_podcasts_and_merges_youtube_comments(self):
        yt_item = schema.SourceItem(
            item_id="abc123XYZ01",
            source="youtube",
            title="Can Muse Replace the iPhone?",
            body="YouTube description",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            author="Bloomberg Podcasts",
            published_at="2026-12-03",
            engagement={"views": 50000, "likes": 1600, "comments": 200},
            metadata={
                "top_comments": [{"author": "alice", "score": 95, "excerpt": "Alan Dye nailed the design point"}],
                "transcript_snippet": "fallback youtube transcript",
            },
        )
        pod_item = schema.SourceItem(
            item_id="abc123XYZ01",
            source="podcasts",
            title="Can Muse Replace the iPhone?",
            body="Podcast body",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            author="Bloomberg Podcasts",
            published_at="2026-12-03",
            engagement={"views": 48678, "likes": 1420, "comments": 190},
            snippet="[08:15 - Alan on leaving Apple] Leaving Apple after twenty years.",
            metadata={
                "video_id": "abc123XYZ01",
                "duration_seconds": 3384,
                "chapters": [{"title": "Alan on leaving Apple", "start_seconds": 495}],
                "timestamped_highlights": [
                    {"text": "Leaving Apple after twenty years.", "start_seconds": 495, "timestamp": "08:15", "url": "https://www.youtube.com/watch?v=abc123XYZ01&t=495s"},
                ],
                "top_comments": [],
            },
        )
        bundle = schema.RetrievalBundle(
            items_by_source={"youtube": [yt_item], "podcasts": [pod_item]},
            items_by_source_and_query={
                ("sq1", "youtube"): [yt_item],
                ("sq2", "podcasts"): [pod_item],
            },
            errors_by_source={},
            source_status={
                "youtube": schema.SourceOutcome(source="youtube", state=health.OK, attempted=True, items_returned=1),
                "podcasts": schema.SourceOutcome(source="podcasts", state=health.OK, attempted=True, items_returned=1),
            },
        )
        pipeline._dedupe_youtube_and_podcasts(bundle)

        assert bundle.items_by_source["youtube"] == []
        assert bundle.items_by_source_and_query[("sq1", "youtube")] == []
        assert bundle.source_status["youtube"].state == schema.NO_RESULTS
        assert "promoted to Podcasts" in (bundle.source_status["youtube"].detail or "")

        merged_pod = bundle.items_by_source["podcasts"][0]
        assert merged_pod.source == "podcasts"
        assert merged_pod.engagement["views"] == 50000
        assert len(merged_pod.metadata["top_comments"]) == 1
        assert len(merged_pod.metadata["chapters"]) == 1
        assert len(merged_pod.metadata["timestamped_highlights"]) == 1

        # Weighted RRF sees ONLY podcasts (no fake multi-source corroboration).
        plan = schema.QueryPlan(
            intent="concept",
            freshness_mode="balanced_recent",
            cluster_mode="story",
            raw_topic="Apple",
            subqueries=[
                schema.SubQuery(label="sq1", search_query="Apple", ranking_query="Apple", sources=["youtube"]),
                schema.SubQuery(label="sq2", search_query="Apple", ranking_query="Apple", sources=["podcasts"]),
            ],
            source_weights={"youtube": 1.0, "podcasts": 1.0},
        )
        cands = fusion.weighted_rrf(bundle.items_by_source_and_query, plan, pool_limit=20, range_from="2026-11-06", range_to="2026-12-06")
        assert len(cands) == 1
        assert cands[0].source == "podcasts"
        assert cands[0].sources == ["podcasts"]

    def test_drill_candidate_level_dedup_merges_youtube_and_podcasts_with_max_rrf(self):
        yt_si = schema.SourceItem(
            item_id="abc123XYZ01", source="youtube", title="Show", body="B",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            engagement={"views": 60000},
            metadata={"top_comments": [{"author": "bob", "score": 55, "excerpt": "great take"}]},
        )
        pod_si = schema.SourceItem(
            item_id="abc123XYZ01", source="podcasts", title="Show", body="B",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            engagement={"views": 50000},
            metadata={"video_id": "abc123XYZ01", "chapters": [{"title": "Part 1", "start_seconds": 60}]},
        )
        yt_cand = schema.Candidate(
            candidate_id="https://youtube.com/watch?v=abc123XYZ01\x1fsource=youtube",
            item_id="abc123XYZ01", source="youtube", sources=["youtube"],
            title="Show", url=yt_si.url, snippet="yt", subquery_labels=["sq1"],
            native_ranks={"sq1:youtube": 1}, local_relevance=0.8, freshness=90,
            engagement=70, source_quality=0.85, rrf_score=0.04, final_score=80.0,
            source_items=[yt_si],
        )
        pod_cand = schema.Candidate(
            candidate_id="https://youtube.com/watch?v=abc123XYZ01",
            item_id="abc123XYZ01", source="podcasts", sources=["podcasts"],
            title="Show", url=pod_si.url, snippet="pod", subquery_labels=["sq2"],
            native_ranks={"sq2:podcasts": 1}, local_relevance=0.85, freshness=90,
            engagement=68, source_quality=0.88, rrf_score=0.03, final_score=75.0,
            source_items=[pod_si],
        )
        cluster = schema.Cluster(
            cluster_id="c1",
            title="Show",
            candidate_ids=[pod_cand.candidate_id, yt_cand.candidate_id],
            representative_ids=[pod_cand.candidate_id, yt_cand.candidate_id],
            sources=["podcasts", "youtube"],
            score=80.0,
        )
        report = schema.Report(
            topic="Apple", range_from="2026-11-06", range_to="2026-12-06",
            generated_at="2026-12-06T00:00:00Z", provider_runtime=None,
            query_plan=schema.QueryPlan("concept", "balanced_recent", "story", "Apple", [], {}),
            clusters=[cluster],
            ranked_candidates=[pod_cand, yt_cand],
            items_by_source={"youtube": [yt_si], "podcasts": [pod_si]},
            errors_by_source={},
        )
        pipeline._dedupe_drill_youtube_and_podcasts(report)

        assert len(report.ranked_candidates) == 1
        surv = report.ranked_candidates[0]
        assert surv.source == "podcasts"
        assert surv.sources == ["podcasts"]
        assert surv.rrf_score == 0.04  # max, not sum (0.07)
        assert surv.final_score == 80.0
        assert len(surv.source_items[0].metadata["top_comments"]) == 1
        assert report.items_by_source["youtube"] == []
        assert report.clusters[0].sources == ["podcasts"]
        assert report.clusters[0].candidate_ids == [pod_cand.candidate_id]


class TestCliPodcastChannelsPlumbing:
    def test_parser_cache_options_and_unsupported_hosted_options(self):
        parser = last30days.build_parser()
        args = parser.parse_args(["Apple", "--podcast-channels", "@AcquiredFM,lexfridman"])
        assert args.podcast_channels == "@AcquiredFM,lexfridman"
        opts = last30days._cache_research_options(args)
        assert opts["podcast_channels"] == "@AcquiredFM,lexfridman"
        unsupported = last30days._unsupported_hosted_options(args)
        assert "--podcast-channels" in unsupported

    def test_podcast_channels_rejected_on_competitors_and_inferred_vs_topics(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["last30days.py", "Stripe vs Adyen", "--podcast-channels", "@AcquiredFM", "--mock"])
        rc_vs = last30days.main()
        assert rc_vs == 2
        assert "single-topic" in capsys.readouterr().err

        monkeypatch.setattr(sys, "argv", ["last30days.py", "Stripe", "--competitors", "--podcast-channels", "@AcquiredFM", "--mock"])
        rc_comp = last30days.main()
        assert rc_comp == 2
        assert "single-topic" in capsys.readouterr().err

        monkeypatch.setattr(sys, "argv", ["last30days.py", "Apple", "--podcast-channels=--exec=evil", "--mock"])
        rc_bad = last30days.main()
        assert rc_bad == 2
        assert "invalid YouTube handle" in capsys.readouterr().err



def test_person_run_forwards_employer_name_to_podcasts(monkeypatch):
    from lib import person

    captured: dict = {}

    def fake_search(topic, from_date, to_date, **kwargs):
        captured["topic"] = topic
        captured.update(kwargs)
        return {"items": [], "error": None, "meta": {}}

    monkeypatch.setattr(pipeline.podcasts, "search_podcasts", fake_search)
    monkeypatch.setattr(pipeline, "_resolve_ytdlp", lambda _cfg=None: (True, None))
    monkeypatch.setattr(pipeline, "_has_ytdlp", lambda _cfg=None: True)
    person_ctx = person.PersonContext(
        full_name="Jane Doe",
        employer_name="Acme",
        employer_domain="acme.com",
        anchors=["Acme"],
    )
    plan = {
        "intent": "concept",
        "freshness_mode": "balanced_recent",
        "cluster_mode": "none",
        "person_run": True,
        "person_identity_anchors": ["Acme"],
        "subqueries": [
            {
                "label": "primary",
                "search_query": "Jane Doe Acme",
                "ranking_query": "What has Jane Doe of Acme said recently?",
                "sources": ["podcasts"],
                "weight": 1.0,
            }
        ],
        "source_weights": {"podcasts": 1.0},
    }
    pipeline.run(
        topic="Jane Doe",
        config={"_person": person_ctx},
        depth="default",
        requested_sources=["podcasts"],
        mock=False,
        external_plan=plan,
        web_backend="none",
        save_dir="",
    )
    assert captured.get("person_run") is True
    assert captured.get("person_employer") == "Acme"
    queries = pipeline.podcasts.build_podcast_queries(
        "Jane Doe", person_run=True, person_employer="Acme"
    )
    assert queries[0].lower() == '"jane doe" acme podcast or interview'


def test_merge_drill_report_merges_youtube_comments_on_canonical_id_collision():
    vid = "dQw4w9WgXcQ"
    canonical_id = f"https://youtube.com/watch?v={vid}"
    yt_si = schema.SourceItem(
        item_id=vid,
        source="youtube",
        title="Show",
        body="B",
        url=f"https://www.youtube.com/watch?v={vid}",
        engagement={"views": 50000, "likes": 1200},
        metadata={
            "video_id": vid,
            "top_comments": [{"author": "@fan", "score": 300, "excerpt": "Great episode"}],
        },
    )
    pod_si = schema.SourceItem(
        item_id=vid,
        source="podcasts",
        title="Show",
        body="B",
        url=f"https://www.youtube.com/watch?v={vid}",
        engagement={"views": 50000, "likes": 1200},
        metadata={
            "video_id": vid,
            "chapters": [{"title": "Topic", "start_seconds": 60}],
        },
    )
    yt_cand = schema.Candidate(
        candidate_id=canonical_id,
        item_id=vid,
        source="youtube",
        sources=["youtube"],
        title="Show",
        url=yt_si.url,
        snippet="yt",
        subquery_labels=["sq1"],
        native_ranks={"sq1:youtube": 1},
        local_relevance=0.8,
        freshness=90,
        engagement=70,
        source_quality=0.85,
        rrf_score=0.04,
        final_score=80.0,
        cluster_id="c1",
        source_items=[yt_si],
    )
    pod_cand = schema.Candidate(
        candidate_id=canonical_id,
        item_id=vid,
        source="podcasts",
        sources=["podcasts"],
        title="Show",
        url=pod_si.url,
        snippet="pod",
        subquery_labels=["sq2"],
        native_ranks={"sq2:podcasts": 1},
        local_relevance=0.85,
        freshness=90,
        engagement=68,
        source_quality=0.88,
        rrf_score=0.03,
        final_score=75.0,
        cluster_id="c1",
        source_items=[pod_si],
    )
    base_cluster = schema.Cluster(
        cluster_id="c1",
        title="Show",
        candidate_ids=[canonical_id],
        representative_ids=[canonical_id],
        sources=["youtube"],
        score=80.0,
        uncertainty="single-source",
    )
    base_report = schema.Report(
        topic="Apple",
        range_from="2026-11-06",
        range_to="2026-12-06",
        generated_at="2026-12-06T00:00:00Z",
        provider_runtime=None,
        query_plan=schema.QueryPlan("concept", "balanced_recent", "story", "Apple", [], {}),
        clusters=[base_cluster],
        ranked_candidates=[yt_cand],
        items_by_source={"youtube": [yt_si]},
        errors_by_source={},
    )
    drill_report = schema.Report(
        topic="Apple",
        range_from="2026-11-06",
        range_to="2026-12-06",
        generated_at="2026-12-06T00:00:00Z",
        provider_runtime=None,
        query_plan=schema.QueryPlan("concept", "balanced_recent", "story", "Apple", [], {}),
        clusters=[
            schema.Cluster(
                cluster_id="d1",
                title="Show",
                candidate_ids=[canonical_id],
                representative_ids=[canonical_id],
                sources=["podcasts"],
                score=75.0,
                uncertainty="single-source",
            )
        ],
        ranked_candidates=[pod_cand],
        items_by_source={"podcasts": [pod_si]},
        errors_by_source={},
    )
    merged = pipeline.merge_drill_report(base_report, drill_report, [base_cluster], target="1")
    assert len(merged.ranked_candidates) == 1
    surv = merged.ranked_candidates[0]
    assert surv.source == "podcasts"
    assert surv.sources == ["podcasts"]
    assert len(surv.source_items[0].metadata["top_comments"]) == 1
    assert merged.items_by_source.get("youtube", []) == []
    assert merged.clusters[0].sources == ["podcasts"]
    assert merged.clusters[0].uncertainty == "single-source"



def test_merge_drill_report_refreshes_unrelated_cluster_sources_after_inplace_replacement():
    vid_unrel = "unrel123456"
    canonical_unrel = f"https://youtube.com/watch?v={vid_unrel}"
    yt_unrel_si = schema.SourceItem(
        item_id=vid_unrel,
        source="youtube",
        title="Unrelated Show",
        body="B",
        url=f"https://www.youtube.com/watch?v={vid_unrel}",
        engagement={"views": 20000},
        metadata={
            "video_id": vid_unrel,
            "top_comments": [{"author": "@u1", "score": 120, "excerpt": "Nice breakdown"}],
        },
    )
    pod_unrel_si = schema.SourceItem(
        item_id=vid_unrel,
        source="podcasts",
        title="Unrelated Show",
        body="B",
        url=f"https://www.youtube.com/watch?v={vid_unrel}",
        engagement={"views": 20000},
        metadata={"video_id": vid_unrel},
    )
    other_si = schema.SourceItem(
        item_id="focused-1",
        source="reddit",
        title="Focused Topic",
        body="Body",
        url="https://reddit.com/r/tech/comments/abc/focused",
        engagement={"score": 100},
    )
    focused_cand = schema.Candidate(
        candidate_id="focused-1",
        item_id="focused-1",
        source="reddit",
        sources=["reddit"],
        title="Focused Topic",
        url=other_si.url,
        snippet="s",
        subquery_labels=["sq1"],
        native_ranks={"sq1:reddit": 1},
        local_relevance=0.9,
        freshness=90,
        engagement=60,
        source_quality=0.8,
        rrf_score=0.05,
        final_score=85.0,
        cluster_id="c-focused",
        source_items=[other_si],
    )
    yt_unrel_cand = schema.Candidate(
        candidate_id=canonical_unrel,
        item_id=vid_unrel,
        source="youtube",
        sources=["youtube"],
        title="Unrelated Show",
        url=yt_unrel_si.url,
        snippet="yt",
        subquery_labels=["sq1"],
        native_ranks={"sq1:youtube": 1},
        local_relevance=0.8,
        freshness=90,
        engagement=60,
        source_quality=0.85,
        rrf_score=0.03,
        final_score=70.0,
        cluster_id="c-unrel",
        source_items=[yt_unrel_si],
    )
    pod_unrel_cand = schema.Candidate(
        candidate_id=canonical_unrel,
        item_id=vid_unrel,
        source="podcasts",
        sources=["podcasts"],
        title="Unrelated Show",
        url=pod_unrel_si.url,
        snippet="pod",
        subquery_labels=["sq2"],
        native_ranks={"sq2:podcasts": 1},
        local_relevance=0.85,
        freshness=90,
        engagement=60,
        source_quality=0.88,
        rrf_score=0.04,
        final_score=75.0,
        cluster_id="d1",
        source_items=[pod_unrel_si],
    )
    c_focused = schema.Cluster(
        cluster_id="c-focused",
        title="Focused Topic",
        candidate_ids=["focused-1"],
        representative_ids=["focused-1"],
        sources=["reddit"],
        score=85.0,
        uncertainty="single-source",
    )
    c_unrel = schema.Cluster(
        cluster_id="c-unrel",
        title="Unrelated Show",
        candidate_ids=[canonical_unrel],
        representative_ids=[canonical_unrel],
        sources=["youtube"],
        score=70.0,
        uncertainty="single-source",
    )
    base_report = schema.Report(
        topic="Apple",
        range_from="2026-11-06",
        range_to="2026-12-06",
        generated_at="2026-12-06T00:00:00Z",
        provider_runtime=None,
        query_plan=schema.QueryPlan("concept", "balanced_recent", "story", "Apple", [], {}),
        clusters=[c_focused, c_unrel],
        ranked_candidates=[focused_cand, yt_unrel_cand],
        items_by_source={"reddit": [other_si], "youtube": [yt_unrel_si]},
        errors_by_source={},
    )
    drill_report = schema.Report(
        topic="Apple",
        range_from="2026-11-06",
        range_to="2026-12-06",
        generated_at="2026-12-06T00:00:00Z",
        provider_runtime=None,
        query_plan=schema.QueryPlan("concept", "balanced_recent", "story", "Apple", [], {}),
        clusters=[
            schema.Cluster(
                cluster_id="d1",
                title="Unrelated Show",
                candidate_ids=[canonical_unrel],
                representative_ids=[canonical_unrel],
                sources=["podcasts"],
                score=75.0,
                uncertainty="single-source",
            )
        ],
        ranked_candidates=[pod_unrel_cand],
        items_by_source={"podcasts": [pod_unrel_si]},
        errors_by_source={},
    )
    merged = pipeline.merge_drill_report(base_report, drill_report, [c_focused], target="1")
    unrel_cluster = next(c for c in merged.clusters if c.cluster_id == "c-unrel")
    assert unrel_cluster.sources == ["podcasts"]
    assert unrel_cluster.uncertainty == "single-source"
    unrel_cand = next(c for c in merged.ranked_candidates if c.candidate_id == canonical_unrel)
    assert unrel_cand.source == "podcasts"
    assert len(unrel_cand.source_items[0].metadata["top_comments"]) == 1
