"""Unit tests for podcasts normalization, signals parity, schema, entity anchors, and fusion keys."""

from __future__ import annotations

from lib import entity_extract, fusion, normalize, registers, rust_accel, schema, signals


def _raw_podcast_item(**overrides):
    base = {
        "video_id": "abc123XYZ01",
        "title": "Can Muse Replace the iPhone?",
        "url": "https://www.youtube.com/watch?v=abc123XYZ01&t=495s",
        "channel_name": "Bloomberg Podcasts",
        "date": "2026-12-03",
        "duration": 3384,
        "chapters": [
            {"title": "Alan on leaving Apple", "start_seconds": 495, "end_seconds": 900, "url": "https://www.youtube.com/watch?v=abc123XYZ01&t=495s"},
        ],
        "engagement": {"views": 48678, "likes": 1420, "comments": 190, "duration": 3384},
        "description": "Deep dive on Apple and Meta.",
        "snippet": "[08:15 - Alan on leaving Apple] Leaving Apple after twenty years.",
        "transcript_snippet": "Leaving Apple after twenty years was the hardest creative call.",
        "transcript_highlights": ["Leaving Apple after twenty years."],
        "timestamped_highlights": [
            {
                "text": "Leaving Apple after twenty years.",
                "start_seconds": 495,
                "timestamp": "08:15",
                "chapter": "Alan on leaving Apple",
                "url": "https://www.youtube.com/watch?v=abc123XYZ01&t=495s",
            }
        ],
        "has_transcript": True,
    }
    base.update(overrides)
    return base


class TestPodcastNormalization:
    def test_canonical_url_duration_in_metadata_and_headline_views(self):
        items = normalize.normalize_source_items(
            "podcasts", [_raw_podcast_item()], "2026-11-06", "2026-12-06",
        )
        assert len(items) == 1
        item = items[0]
        assert item.url == "https://www.youtube.com/watch?v=abc123XYZ01"
        assert "duration" not in item.engagement
        assert item.metadata["duration_seconds"] == 3384
        assert item.snippet.startswith("[08:15 - Alan on leaving Apple]")
        assert item.metadata["timestamped_highlights"][0]["url"].endswith("&t=495s")

        # Headline engagement picks views, never duration seconds.
        cand = schema.Candidate(
            candidate_id=fusion.candidate_key(item),
            item_id=item.item_id,
            source="podcasts",
            sources=["podcasts"],
            title=item.title,
            url=item.url,
            snippet=item.snippet,
            subquery_labels=["primary"],
            native_ranks={"primary:podcasts": 1},
            local_relevance=0.9,
            freshness=95,
            engagement=70,
            source_quality=0.88,
            rrf_score=0.05,
            source_items=[item],
        )
        assert schema._headline_engagement(cand) == 48678

    def test_evergreen_fallback_survives_normalization_and_respects_upper_bound(self):
        older_fb = _raw_podcast_item(date="2026-04-14", evergreen_fallback=True)
        future_fb = _raw_podcast_item(video_id="futureVid01", date="2026-12-20", evergreen_fallback=True)
        kept = normalize.normalize_source_items(
            "podcasts", [older_fb, future_fb], "2026-11-06", "2026-12-06", freshness_mode="balanced_recent",
        )
        assert [i.item_id for i in kept] == ["abc123XYZ01"]

        # Untagged out-of-window podcast on non-person balanced_recent is dropped.
        older_untagged = _raw_podcast_item(date="2026-04-14")
        dropped = normalize.normalize_source_items(
            "podcasts", [older_untagged], "2026-11-06", "2026-12-06", freshness_mode="balanced_recent",
        )
        assert dropped == []

    def test_matches_person_identity_reads_chapter_titles(self):
        item = normalize.normalize_source_items(
            "podcasts",
            [_raw_podcast_item(
                title="Leadership Talk",
                description="Founder conversation",
                snippet="Discussing building products",
                transcript_snippet="",
                transcript_highlights=[],
                chapters=[{"title": "Scaling engineering at Acme Corp", "start_seconds": 300, "end_seconds": 600}],
            )],
            "2026-11-06",
            "2026-12-06",
        )[0]
        assert entity_extract.matches_person_identity(item, ["Acme Corp"], person_run=True) is True
        assert entity_extract.matches_person_identity(item, ["OtherCo"], person_run=True) is False


class TestPodcastFusionAndSignals:
    def test_candidate_key_canonicalizes_all_youtube_url_forms_and_merges_enrichment(self):
        urls = [
            "https://www.youtube.com/watch?v=abc123XYZ01",
            "https://www.youtube.com/watch?v=abc123XYZ01&t=495s",
            "https://youtu.be/abc123XYZ01?si=track123",
            "https://m.youtube.com/watch?v=abc123XYZ01&feature=share",
            "https://www.youtube.com/live/abc123XYZ01",
            "https://www.youtube.com/embed/abc123XYZ01?list=PLone",
            "https://www.youtube-nocookie.com/embed/abc123XYZ01?start=495",
            "https://youtube-nocookie.com/embed/abc123XYZ01",
        ]
        keys = set()
        for url in urls:
            it = schema.SourceItem(item_id="1", source="podcasts", title="T", body="B", url=url)
            keys.add(fusion.candidate_key(it))
        assert keys == {"https://youtube.com/watch?v=abc123XYZ01"}

        # Multi-subquery enrichment merge retains chapters + timestamped_highlights + top_comments.
        a = schema.SourceItem(
            item_id="1", source="podcasts", title="T", body="B",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            engagement={"views": 1000},
            metadata={"top_comments": [{"author": "alice", "score": 40, "excerpt": "great episode"}]},
        )
        b = schema.SourceItem(
            item_id="2", source="podcasts", title="T", body="B",
            url="https://www.youtube.com/watch?v=abc123XYZ01",
            engagement={"views": 1500},
            metadata={
                "chapters": [{"title": "Intro", "start_seconds": 0}],
                "timestamped_highlights": [{"text": "quote", "start_seconds": 10, "url": "https://www.youtube.com/watch?v=abc123XYZ01&t=10s"}],
            },
        )
        merged = fusion.merge_source_items(a, b)
        assert merged.engagement["views"] == 1500
        assert len(merged.metadata["top_comments"]) == 1
        assert len(merged.metadata["chapters"]) == 1
        assert len(merged.metadata["timestamped_highlights"]) == 1

    def test_non_video_embeds_keep_their_playlist_or_channel_identity(self):
        for host in ("www.youtube.com", "www.youtube-nocookie.com"):
            for player in ("videoseries?list=PL", "live_stream?channel=UC"):
                items = [
                    schema.SourceItem(
                        item_id=suffix, source="youtube", title=suffix, body="",
                        url=f"https://{host}/embed/{player}{suffix}",
                    )
                    for suffix in ("one", "two")
                ]
                assert len(fusion.collapse_duplicate_urls(items)) == 2
                for item in items:
                    assert fusion.youtube_video_id_from_url(item.url) is None

    def test_privacy_enhanced_player_only_matches_embed_urls(self):
        for url in (
            "https://www.youtube-nocookie.com/watch?v=abc123XYZ01",
            "https://youtube-nocookie.com.example.org/embed/abc123XYZ01",
            "https://www.youtube-nocookie.com/embed/",
        ):
            assert fusion.youtube_video_id_from_url(url) is None

    def test_signals_parity_no_viral_noise_bypass_and_register_weights(self):
        off_topic_viral = schema.SourceItem(
            item_id="viral01",
            source="podcasts",
            title="Zane Lowe Pop Music Special",
            body="Pop star interview",
            url="https://www.youtube.com/watch?v=viral01",
            engagement={"views": 2_000_000, "likes": 80_000, "comments": 4_000},
            snippet="Talking about the album tour",
        )
        assert signals.source_quality("podcasts") == 0.88
        on_topic = schema.SourceItem(
            item_id="good01",
            source="podcasts",
            title="Apple Silicon Deep Dive",
            body="Apple strategy",
            url="https://www.youtube.com/watch?v=good01",
            engagement={"views": 50_000, "likes": 1_500, "comments": 100},
            snippet="Apple hardware roadmap discussion",
        )
        annotated = signals.annotate_stream(
            [off_topic_viral, on_topic], "Apple", "balanced_recent", "2026-12-06", 30,
        )
        by_id = {it.item_id: it for it in annotated}
        assert by_id["viral01"].local_relevance == 0.0
        # Unlike YouTube, podcasts does NOT get unconditional snippet prune exemption.
        pruned = signals.prune_low_relevance(annotated, minimum=0.1)
        assert [it.item_id for it in pruned] == ["good01"]

        # Engagement scoring uses YouTube's view-weighted curve cleanly.
        score = signals.engagement_score(off_topic_viral)
        assert score is not None and score >= 90

        # Audience registers include podcasts emphasis.
        assert registers.get_register("creator").emphasis_for("podcasts") == 1.40
        assert registers.get_register("exec").emphasis_for("podcasts") == 1.15

        # QueryPlan round-trip preserves podcast_channels.
        qp = schema.query_plan_from_dict({
            "intent": "concept",
            "freshness_mode": "balanced_recent",
            "cluster_mode": "story",
            "raw_topic": "Apple",
            "subqueries": [{"label": "primary", "search_query": "Apple", "ranking_query": "Apple", "sources": ["podcasts"]}],
            "source_weights": {"podcasts": 1.0},
            "podcast_channels": ["@AcquiredFM"],
        })
        assert qp.podcast_channels == ["@AcquiredFM"]
