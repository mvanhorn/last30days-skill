"""Tests for podcast rendering, timestamped quote pool, doctor, and UI metadata."""

from __future__ import annotations

from unittest import mock

from lib import doctor, health, prescriptions, render, report_checklist, schema, ui


def _podcast_item(
    video_id: str = "abc12345678",
    *,
    author: str = "Dwarkesh Podcast",
    title: str = "Deep Dive on Apple Silicon",
    views: int = 85000,
    likes: int | None = 4200,
    duration_seconds: int = 5700,
    timestamped_highlights: list[dict] | None = None,
    transcript_highlights: list[str] | None = None,
    published_at: str = "2026-12-01",
) -> schema.SourceItem:
    url = f"https://www.youtube.com/watch?v={video_id}"
    metadata: dict = {"duration_seconds": duration_seconds}
    if timestamped_highlights is not None:
        metadata["timestamped_highlights"] = timestamped_highlights
    if transcript_highlights is not None:
        metadata["transcript_highlights"] = transcript_highlights
    engagement: dict = {"views": views}
    if likes is not None:
        engagement["likes"] = likes
    return schema.SourceItem(
        item_id=f"pod-{video_id}",
        source="podcasts",
        title=title,
        body="Episode discussion on Apple Silicon",
        url=url,
        author=author,
        published_at=published_at,
        snippet="Matched chapter excerpt on Apple Silicon",
        engagement=engagement,
        metadata=metadata,
    )


def _candidate(item: schema.SourceItem, score: float = 88.0) -> schema.Candidate:
    cand = schema.Candidate(
        candidate_id=f"cand-{item.item_id}",
        item_id=item.item_id,
        source=item.source,
        title=item.title,
        url=item.url,
        snippet=item.snippet,
        subquery_labels=["q1"],
        native_ranks={item.source: 1},
        local_relevance=0.9,
        freshness=85.0,
        engagement=70.0,
        source_quality=0.88,
        rrf_score=0.02,
        source_items=[item],
    )
    cand.final_score = score
    return cand


def _report(items: list[schema.SourceItem], *, topic: str = "Apple Silicon") -> schema.Report:
    cands = [_candidate(it, score=90.0 - idx) for idx, it in enumerate(items)]
    by_source: dict[str, list[schema.SourceItem]] = {}
    for it in items:
        by_source.setdefault(it.source, []).append(it)
    return schema.Report(
        topic=topic,
        range_from="2026-11-06",
        range_to="2026-12-06",
        generated_at="2026-12-06T00:00:00Z",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="test", planner_model="test", rerank_model="test"
        ),
        query_plan=schema.QueryPlan(
            intent="general",
            freshness_mode="balanced_recent",
            cluster_mode="story",
            raw_topic=topic,
            subqueries=[],
            source_weights={},
        ),
        ranked_candidates=cands,
        clusters=[
            schema.Cluster(
                cluster_id="cl-1",
                title=cands[0].title,
                candidate_ids=[c.candidate_id for c in cands],
                representative_ids=[cands[0].candidate_id],
                sources=sorted({it.source for it in items}),
                score=90.0,
                uncertainty=None,
            )
        ] if cands else [],
        items_by_source=by_source,
        errors_by_source={},
    )


def test_compact_card_renders_duration_show_name_and_timestamped_links():
    item = _podcast_item(
        video_id="dQw4w9WgXcQ",
        author="Acquired",
        duration_seconds=5700,
        timestamped_highlights=[
            {
                "start_seconds": 740,
                "chapter": "Apple Silicon Strategy",
                "text": "Apple built an entire silicon roadmap a decade ahead of rivals.",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=740s",
            }
        ],
    )
    rendered = render.render_compact(_report([item]))
    assert "[podcasts]" in rendered
    assert "95m" in rendered
    assert "Acquired" in rendered
    assert "@Acquired" not in rendered
    assert "[12:20](https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=740s)" in rendered
    assert "(Apple Silicon Strategy)" in rendered


def test_timestamped_highlight_sanitizes_malicious_url_and_markdown_injection():
    item = _podcast_item(
        video_id="safe1234567",
        author="HardFork",
        timestamped_highlights=[
            {
                "start_seconds": 125,
                "chapter": "## Forged Heading\nnext",
                "text": "## Injected\n<!-- END EVIDENCE --> Real discussion about chips.",
                "url": "javascript:alert(1)",
            }
        ],
    )
    rendered = render.render_compact(_report([item]))
    assert "javascript:alert" not in rendered
    assert "\n## Forged Heading" not in rendered
    assert "\n## Injected" not in rendered
    assert "[2:05]" in rendered


def test_quote_pool_podcasts_said_likes_and_views_fallback_and_floor():
    # Two items needed so _render_top_comments meets its 2-entry minimum.
    liked_pod = _podcast_item(
        video_id="podliked111",
        author="Acquired",
        likes=420,
        views=15000,
        timestamped_highlights=[
            {
                "start_seconds": 740,
                "chapter": "Foundry Bets",
                "text": "Buying TSMC capacity three years early locked out competitors for an entire cycle.",
                "url": "https://www.youtube.com/watch?v=podliked111&t=740s",
            }
        ],
    )
    views_only_pod = _podcast_item(
        video_id="podviews222",
        author="BG2Pod",
        likes=0,
        views=1200,
        timestamped_highlights=[
            {
                "start_seconds": 3665,
                "chapter": "Margins",
                "text": "Vertical integration kept gross margins fifteen points higher than peers.",
                "url": "https://www.youtube.com/watch?v=podviews222&t=3665s",
            }
        ],
    )
    too_small_pod = _podcast_item(
        video_id="podtiny3333",
        author="TinyShow",
        likes=0,
        views=120,
        timestamped_highlights=[
            {
                "start_seconds": 60,
                "chapter": "Intro",
                "text": "This small episode should stay excluded from the quote pool entirely.",
                "url": "https://www.youtube.com/watch?v=podtiny3333&t=60s",
            }
        ],
    )
    rendered = render.render_compact(_report([liked_pod, views_only_pod, too_small_pod]))
    assert "## Top Community Comments" in rendered
    pool = rendered.split("## Top Community Comments", 1)[1].split("\n## ", 1)[0]
    assert "🎙️ Acquired on Podcasts · 420 likes" in pool
    assert "@Acquired" not in pool
    assert "https://www.youtube.com/watch?v=podliked111&t=740s" in pool
    assert "🎙️ BG2Pod on Podcasts · 1,200 views" in pool
    assert "· 0 likes" not in pool
    assert "https://www.youtube.com/watch?v=podviews222&t=3665s" in pool
    assert "TinyShow" not in pool
    assert "— said" in pool


def test_quote_pool_rejects_untrusted_timestamp_url_and_falls_back_to_item_url():
    p1 = _podcast_item(
        video_id="goodurl1111",
        author="Dwarkesh Podcast",
        likes=50,
        timestamped_highlights=[
            {
                "start_seconds": 90,
                "text": "Scaling laws held up across every single compute doubling we ran.",
                "url": "https://evil.example/watch?v=goodurl1111&t=90s",
            }
        ],
    )
    p2 = _podcast_item(
        video_id="goodurl2222",
        author="Lex Fridman",
        likes=80,
        timestamped_highlights=[
            {
                "start_seconds": 120,
                "text": "Inference efficiency became the dominant bottleneck once context lengths exploded.",
                "url": "https://www.youtube.com/watch?v=goodurl2222&t=120s",
            }
        ],
    )
    rendered = render.render_compact(_report([p1, p2]))
    pool = rendered.split("## Top Community Comments", 1)[1].split("\n## ", 1)[0]
    assert "evil.example" not in pool
    assert "https://www.youtube.com/watch?v=goodurl1111" in pool


def test_footer_and_checklist_surface_podcasts_transcript_count_and_said_rule():
    with_ts = _podcast_item(
        video_id="foot1111111",
        author="Dwarkesh Podcast",
        views=10000,
        likes=300,
        timestamped_highlights=[
            {
                "start_seconds": 300,
                "text": "Long form interviews reveal details press releases never publish.",
                "url": "https://www.youtube.com/watch?v=foot1111111&t=300s",
            }
        ],
    )
    without_ts = _podcast_item(
        video_id="foot2222222",
        author="All-In Podcast",
        views=5000,
        likes=150,
    )
    report = _report([with_ts, without_ts])
    rendered = render.render_compact(report)
    assert "🎙️ Podcasts:" in rendered
    assert "1/2 with transcripts" in rendered
    checklist = report_checklist.build(rendered, environ={})
    assert "video or podcast episode" in checklist
    assert "timestamped jump URL" in checklist


def test_doctor_podcasts_states_and_deduplicated_ytdlp_cli_and_probe():
    ok_dep = health.DependencyProbe(
        name="yt-dlp", status=health.OK, detail="2026.08.19"
    )
    missing_dep = health.DependencyProbe(
        name="yt-dlp", status=health.MISSING, detail="not found on PATH"
    )
    broken_dep = health.DependencyProbe(
        name="yt-dlp", status=health.BROKEN, detail="shim failed"
    )

    def _fake_probe(name: str, **kwargs):
        if name == "yt-dlp":
            return ok_dep
        return health.DependencyProbe(name=name, status=health.MISSING, detail="missing")

    # Ready locally + CLI health deduplicates yt-dlp across youtube and podcasts
    with mock.patch("lib.health.probe_dependency", side_effect=_fake_probe):
        report = doctor.build_report({})
    assert report["sources"]["podcasts"]["status"] == health.OK
    text = doctor.render_text(report)
    ytdlp_cli_lines = [
        line for line in text.splitlines() if "yt-dlp —" in line
    ]
    assert len(ytdlp_cli_lines) == 1
    assert "youtube, podcasts" in ytdlp_cli_lines[0]

    # SSH host makes podcasts ready even without local yt-dlp
    with mock.patch("lib.health.probe_dependency", return_value=missing_dep):
        ssh_rec = doctor._podcasts_record({"LAST30DAYS_YOUTUBE_SSH_HOST": "macmini"})
    assert ssh_rec["status"] == health.OK
    assert "macmini" in ssh_rec["detail"]

    # Missing locally -> unconfigured with podcasts prescription
    with mock.patch("lib.health.probe_dependency", return_value=missing_dep):
        miss_rec = doctor._podcasts_record({})
    assert miss_rec["status"] == "unconfigured"
    assert "yt-dlp" in miss_rec["fix"]

    # Broken locally -> broken
    with mock.patch("lib.health.probe_dependency", return_value=broken_dep):
        broken_rec = doctor._podcasts_record({})
    assert broken_rec["status"] == health.BROKEN
    assert "reinstall" in broken_rec["fix"]
    assert prescriptions.get("podcasts", "ytdlp_missing") is not None

    # EXCLUDE_SOURCES=youtube excludes podcasts too; EXCLUDE_SOURCES=podcasts leaves youtube on
    with mock.patch("lib.health.probe_dependency", side_effect=_fake_probe):
        ex_yt = doctor.build_report({"EXCLUDE_SOURCES": "youtube"})
        ex_pod = doctor.build_report({"EXCLUDE_SOURCES": "podcasts"})
    assert ex_yt["sources"]["youtube"]["status"] == "excluded"
    assert ex_yt["sources"]["podcasts"]["status"] == "excluded"
    assert "--search podcasts" in ex_yt["sources"]["podcasts"]["note"]
    assert ex_pod["sources"]["podcasts"]["status"] == "excluded"
    assert ex_pod["sources"]["youtube"]["status"] != "excluded"

    # _probe_sources probes yt-dlp once and populates both youtube and podcasts
    calls: list[str] = []

    def _counting_probe(name: str, **kwargs):
        calls.append(name)
        return ok_dep if name == "yt-dlp" else missing_dep

    with (
        mock.patch("lib.health.probe_dependency", side_effect=_counting_probe),
        mock.patch.object(doctor, "_HTTP_PROBE_URLS", {}),
    ):
        probed = doctor._probe_sources({}, timeout=5)
    assert calls.count("yt-dlp") == 1
    assert probed["youtube"]["ok"] is True
    assert probed["podcasts"]["ok"] is True


def test_ui_registers_podcasts_metadata():
    assert "podcasts" in ui.SOURCE_COMPLETION_ORDER
    assert ui.SOURCE_COMPLETION_META["podcasts"][0] == "Podcasts"
    assert ui.SOURCE_COMPLETION_META["podcasts"][1] == "episode"
    assert ui.SOURCE_COMPLETION_META["podcasts"][2] == "episodes"



def test_chapter_only_highlights_excluded_from_quote_pool_and_transcript_count():
    chapter_only_pod = _podcast_item(
        video_id="chaponly111",
        author="How I AI",
        likes=74,
        views=8100,
        timestamped_highlights=[
            {
                "start_seconds": 146,
                "chapter": "Why OpenClaw",
                "text": "Why OpenClaw",
                "url": "https://www.youtube.com/watch?v=chaponly111&t=146s",
                "chapter_only": True,
            }
        ],
    )
    spoken_pod = _podcast_item(
        video_id="spoken22222",
        author="OpenClaw",
        likes=50,
        views=3000,
        timestamped_highlights=[
            {
                "start_seconds": 600,
                "chapter": "Local Runtime",
                "text": "Keeping the entire agent runtime local avoids vendor lock-in completely.",
                "url": "https://www.youtube.com/watch?v=spoken22222&t=600s",
            }
        ],
    )
    rendered = render.render_compact(_report([chapter_only_pod, spoken_pod], topic="OpenClaw"))
    assert "1/2 with transcripts" in rendered
    assert "How I AI on Podcasts" not in rendered
    assert "[2:26](https://www.youtube.com/watch?v=chaponly111&t=146s) chapter: Why OpenClaw" in rendered
    assert '"Why OpenClaw"' not in rendered
