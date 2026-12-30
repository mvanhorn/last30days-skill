"""Footer rendering: non-populated sources are dropped from the emoji tree.

Covers U1 of the doctor-classification-and-footer-noresults plan. A source that
returned zero items - whether it completed cleanly (NO_RESULTS) or failed
(RATE_LIMITED / UNREACHABLE) - must not appear as its own emoji-tree line. The
failure signal stays visible in the evidence blocks (## Partial Coverage /
## Source Coverage) so synthesis still sees it (R7), just not in the user-facing
footer.
"""

import pytest

from lib import health, render, schema


def test_mixed_instagram_feed_labels_photos_and_carousels_in_reports():
    items = [
        schema.SourceItem(item_id=f"IG{n}", source="instagram", title=kind, body="", url=f"https://www.instagram.com/p/{n}/",
                          metadata={"instagram_media_type": kind}, engagement={"likes": 3})
        for n, kind in enumerate(("photo", "carousel", "reel"))
    ]
    report = _report(items_by_source={"instagram": items})
    line = render._build_source_footer_lines(report)[0]
    assert "3 posts" in line and "1 photo" in line and "1 carousel" in line and "1 reel" in line
    assert "9 likes" in line and "views" not in line
    assert line in render.render_for_html(report)


def _report(*, items_by_source=None, source_status=None, errors_by_source=None):
    return schema.Report(
        topic="test topic",
        range_from="2026-06-10",
        range_to="2026-07-10",
        generated_at="2026-07-10T18:22:03Z",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="gemini",
            planner_model="test-planner",
            rerank_model="test-reranker",
        ),
        query_plan=schema.QueryPlan(
            intent="general",
            freshness_mode="balanced_recent",
            cluster_mode="story",
            raw_topic="test topic",
            subqueries=[
                schema.SubQuery(
                    label="primary",
                    search_query="test topic",
                    ranking_query="test topic",
                    sources=["reddit"],
                )
            ],
            source_weights={"reddit": 1.0},
        ),
        clusters=[],
        ranked_candidates=[],
        items_by_source=items_by_source or {},
        errors_by_source=errors_by_source or {},
        source_status=source_status or {},
    )


def _reddit_item():
    return schema.SourceItem(
        item_id="r1",
        source="reddit",
        title="A thread",
        body="body",
        url="https://reddit.com/r/test/comments/1",
    )


def test_compact_keeps_untyped_source_failures_visible():
    report = _report(
        items_by_source={"reddit": [_reddit_item()]},
        errors_by_source={"x": "unavailable from legacy runner"},
    )
    text = render.render_compact(report)
    assert "## Partial Coverage" in text
    assert "X failed" in text
    assert "- X: 0 items (failed)" in text
    assert "unavailable from legacy runner" not in text


def test_footer_omits_clean_no_results_sources():
    report = _report(
        items_by_source={"reddit": [_reddit_item()]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
            "jobs": schema.SourceOutcome(source="jobs", state=schema.NO_RESULTS),
            "polymarket": schema.SourceOutcome(source="polymarket", state=schema.NO_RESULTS),
            "youtube": schema.SourceOutcome(source="youtube", state=schema.NO_RESULTS),
        },
    )

    text = render.render_compact(report)

    # Populated source stays.
    assert "🟠 Reddit: 1 thread" in text
    # Clean zero-result sources do not get a footer line.
    assert "Jobs: no results" not in text
    assert "Polymarket: no results" not in text
    assert "YouTube: no results" not in text


def test_footer_omits_errored_zero_item_source_but_keeps_evidence():
    report = _report(
        items_by_source={"reddit": [_reddit_item()]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
            "x": schema.SourceOutcome(
                source="x",
                state=schema.RATE_LIMITED,
                detail="HTTP 429 after retry budget",
                fix_hint="doctor",
            ),
        },
        errors_by_source={"x": "HTTP 429 after retry budget"},
    )

    text = render.render_compact(report)

    # The failed zero-item source is dropped from the emoji-tree footer.
    assert "🔵 X: rate-limited" not in text
    # ... but its failure is still visible to synthesis in the evidence blocks (R7).
    assert "## Partial Coverage" in text
    assert "A failed source is not evidence of no discussion" in text


def test_market_probability_display_requires_unit_interval():
    assert render._format_polymarket_pct(-0.1) is None
    assert render._format_polymarket_pct(1.25) is None
    assert render._format_polymarket_pct(0.0) == "0.0%"
    assert render._format_polymarket_pct(0.095) == "9.5%"
    assert render._format_polymarket_pct(1.0) == "100%"


def test_invalid_saved_headline_can_fall_back_to_valid_market_odds():
    item = schema.SourceItem(
        item_id="market", source="polymarket", title="Will an event happen?",
        body="", url="https://example.test/market",
        metadata={"headline": {"question": "Will an event happen?", "price": 1.25},
                  "outcome_prices": [["Yes", 0.45], ["No", 0.55]]},
    )
    entry = render._polymarket_footer_entry(item)
    assert entry is not None
    assert entry[1] == "45%"


def test_invalid_yes_and_matched_prices_leave_explicit_no_odds():
    item = schema.SourceItem(
        item_id="market", source="polymarket", title="Will Nova launch?",
        body="", url="https://example.test/market",
        metadata={
            "headline": {"question": "Will Nova launch?", "price": 1.25},
            "outcome_prices": [["Yes", 1.25], ["No", 0.55]],
            "matched_market": {"rank": 1, "price": 1.25, "label": "Nova"},
        },
    )
    text = render.render_compact(_report(items_by_source={"polymarket": [item]}))
    assert "📊 Polymarket: 1 market │ Nova launch: No 55%" in text
    assert "📊 Polymarket · Nova launch: No at 55% — https://example.test/market" in text


@pytest.mark.parametrize(("price", "expected"), [
    (-0.1, ""),
    (1.25, ""),
    (0, "📊 Polymarket · Winner: Team 0%"),
    (0.145, "📊 Polymarket · Winner: Team 14.5%"),
    (1, "📊 Polymarket · Winner: Team 100%"),
])
def test_standalone_matched_market_requires_a_probability(price, expected):
    item = schema.SourceItem(
        item_id="market", source="polymarket", title="Winner",
        body="", url="https://example.test/market",
        metadata={"matched_market": {"rank": 1, "price": price, "label": "Team"}},
    )
    assert render._polymarket_odds_line(item, "2026") == expected


def test_invalid_saved_odds_cannot_hide_a_valid_matched_price():
    item = schema.SourceItem(
        item_id="market", source="polymarket", title="Winner",
        body="", url="https://example.test/market",
        metadata={
            "matched_market": {"rank": 1, "price": 0.145, "label": "Team"},
            "odds": {"kind": "outcomes", "parts": [
                {"label": "Team", "price": 1.25},
                {"label": "Rival", "price": 0.5, "move": [2, "today"]},
            ]},
        },
    )
    assert render._polymarket_odds_line(item, "2026") == (
        "📊 Polymarket · Winner: Team 14.5% · Rival at 50% (up 2 pts today)"
    )


def test_footer_preserves_save_path_when_all_sources_empty():
    # Every source returned zero items -> no source lines, but the durable
    # raw-file citation must still render (regression guard for the U1 loop
    # removal, which previously suppressed the whole footer incl. save path).
    report = _report(
        source_status={
            "jobs": schema.SourceOutcome(source="jobs", state=schema.NO_RESULTS),
            "x": schema.SourceOutcome(
                source="x", state=schema.RATE_LIMITED, detail="429", fix_hint="doctor"
            ),
        },
    )
    footer = render._render_emoji_footer(report, "/tmp/l30d-scratch/topic-raw.md")

    text = "\n".join(footer)
    assert "✅ All agents reported back!" in text
    assert "Raw results saved to /tmp/l30d-scratch/topic-raw.md" in text
    # No per-source line for the zero-item sources.
    assert "Jobs" not in text
    assert "rate-limited" not in text


def test_footer_empty_with_no_save_path_returns_nothing():
    report = _report(
        source_status={"jobs": schema.SourceOutcome(source="jobs", state=schema.NO_RESULTS)},
    )
    assert render._render_emoji_footer(report, None) == []


def test_library_block_carries_explainer_when_populated():
    report = _report(items_by_source={"reddit": [_reddit_item()]})
    report.library_context = [
        schema.LibraryContext(
            topic="test topic",
            published_date="2026-07-01",
            headline="a prior finding",
            summary="a prior finding",
            source_kind="brief",
        )
    ]

    text = render.render_compact(report)

    assert "## From your library" in text
    assert "Prior saved runs" in text
    assert "LAST30DAYS_LIBRARY_CONTEXT=off" in text


def test_library_block_and_explainer_absent_when_empty():
    report = _report(items_by_source={"reddit": [_reddit_item()]})
    text = render.render_compact(report)
    assert "## From your library" not in text
    assert "Prior saved runs" not in text


def test_footer_keeps_partial_populated_source_without_warning_text():
    """A source that returned SOME items but then failed stays in the footer
    as counts only: run diagnostics live in doctor --postmortem, the saved raw
    file, and the model-facing ## Partial Coverage note, never on the
    user-facing conclusion surface."""
    ig_item = schema.SourceItem(
        item_id="ig1",
        source="instagram",
        title="A reel",
        body="caption",
        url="https://instagram.com/reel/1",
    )
    report = _report(
        items_by_source={"reddit": [_reddit_item()], "instagram": [ig_item]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
            "instagram": schema.SourceOutcome(
                source="instagram",
                state=schema.PARTIAL,
                items_returned=1,
                detail="HTTP 400: Bad Request",
                fix_hint="doctor",
            ),
        },
    )

    text = render.render_compact(report)

    assert "📸 Instagram: 1 reel" in text
    footer = text.split("✅ All agents reported back!", 1)[1]
    assert "⚠" not in footer
    assert "run doctor" not in footer
    assert "## Partial Coverage" in text
    assert "Instagram" in text.split("## Partial Coverage", 1)[1].split("\n\n", 1)[0] or "Instagram partial" in text


def test_footer_auth_failed_populated_source_has_no_warning_text():
    ig_item = schema.SourceItem(
        item_id="ig1",
        source="instagram",
        title="A reel",
        body="caption",
        url="https://instagram.com/reel/1",
    )
    report = _report(
        items_by_source={"reddit": [_reddit_item()], "instagram": [ig_item]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
            "instagram": schema.SourceOutcome(
                source="instagram",
                state=schema.AUTH_FAILED,
                items_returned=1,
                detail="HTTP 401",
                fix_hint="doctor",
            ),
        },
    )

    text = render.render_compact(report)
    footer = text.split("✅ All agents reported back!", 1)[1]

    assert "📸 Instagram: 1 reel" in footer
    assert "⚠" not in footer
    assert "auth-failed" in text.split("## Partial Coverage", 1)[1]


def test_compact_drops_source_failure_warnings_and_source_errors_block():
    report = _report(
        items_by_source={"reddit": [_reddit_item()]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
            "jobs": schema.SourceOutcome(source="jobs", state=schema.UNREACHABLE, items_returned=0, detail="DNS"),
        },
    )
    report.warnings = [
        "Some sources failed: jobs",
        "Some sources returned partial results (degraded): reddit",
        "Evidence is thin for this topic.",
    ]
    report.errors_by_source = {"jobs": "URL Error: nodename nor servname provided"}

    compact = render.render_compact(report)
    assert "## Source Errors" not in compact
    assert "Some sources failed" not in compact
    assert "returned partial results" not in compact
    assert "Evidence is thin for this topic." in compact

    full = render.render_full(report)
    assert "## Source Errors" in full

    payload = schema.to_dict(report)
    assert payload["warnings"] == report.warnings
    assert payload["errors_by_source"] == {"jobs": "URL Error: nodename nor servname provided"}
    assert payload["source_status"]["jobs"]["state"] == schema.UNREACHABLE


def test_future_and_invalid_dates_do_not_count_as_recent_evidence():
    def item(date):
        return schema.SourceItem(item_id=date, source="reddit", title="Evidence", body="",
                                 url="https://example.test/", published_at=date)

    report = _report(items_by_source={"reddit": [
        item("2026-07-03"),
        item("2026-07-11T00:30:00+02:00"),
        item("2026-07-10T23:30:00-02:00"),
        item("2026-07-11"),
        item("not a date"),
        item(12345),
    ]})
    text = render.render_compact(report)
    assert "2 of 2 dated items are from the last 7 days" in text


def test_footer_carries_freshness_verdict():
    """The freshness verdict reaches the footer, not just the report body."""
    stale = [
        schema.SourceItem(
            item_id=f"r{i}",
            source="reddit",
            title=f"Old thread {i}",
            body="body",
            url=f"https://reddit.com/r/test/comments/{i}",
            published_at="2026-06-12",
            date_confidence="high",
        )
        for i in range(6)
    ]
    report = _report(
        items_by_source={"reddit": stale},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=6),
        },
    )

    text = render.render_compact(report)

    assert "🕒" in text
    assert "from the last 7 days" in text


def test_footer_freshness_line_absent_when_evidence_is_recent():
    fresh = [
        schema.SourceItem(
            item_id=f"r{i}",
            source="reddit",
            title=f"Fresh thread {i}",
            body="body",
            url=f"https://reddit.com/r/test/comments/{i}",
            published_at="2026-07-08",
            date_confidence="high",
        )
        for i in range(6)
    ]
    report = _report(
        items_by_source={"reddit": fresh},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=6),
        },
    )

    assert "🕒" not in render.render_compact(report)


def test_github_snapshot_cards_are_visible_but_do_not_count_as_recent_events():
    cards = [
        schema.SourceItem(
            item_id=f"repo-{i}", source="github", title=f"Project {i}", body="",
            url=f"https://github.com/example/project-{i}", published_at="2026-07-10",
            metadata={"date_is_snapshot": True},
        )
        for i in range(3)
    ]
    report = _report(items_by_source={"github": cards})
    text = render.render_compact(report)
    assert "GitHub: 3 items" in text
    assert "no usable dated evidence" in text

    # An actual release and a legacy item with no snapshot marker keep their dates.
    cards[0].metadata["date_is_snapshot"] = False
    cards[1].metadata.clear()
    cards[1].published_at = "2026-06-15"
    assert "1 of 2 dated items" in render.render_compact(report)

    restored = schema.report_from_dict(schema.to_dict(report))
    assert "1 of 2 dated items" in render.render_full(restored, save_path="topic-raw.md")
    assert "1 of 2 dated items" in render.render_for_html(restored)
    assert any("1 of 2 dated items" in note for note in render.collect_html_warnings(restored))


def test_archived_github_counts_keep_their_observation_date_across_renderers():
    repo = schema.SourceItem(
        item_id="repo", source="github", title="Release", body="", url="https://github.com/example/one",
        published_at="2026-07-08", engagement={"stars": 1200, "open_issues": 17},
        metadata={"repo_counts_observed_on": "2026-07-12"},
    )
    profile = schema.SourceItem(
        item_id="person", source="github", title="Contribution velocity", body="", url="https://github.com/example",
        engagement={"merged_prs": 3, "total_prs": 8},
    )
    report = _report(items_by_source={"github": [repo, profile]})
    report.generated_at = "2026-07-15T00:30:00+02:00"
    restored = schema.report_from_dict(schema.to_dict(report))
    note = "stars and open issues/PRs observed 2026-07-12 UTC"
    for output in (
        render.render_compact(restored), render.render_full(restored, save_path="saved.md"),
        render.render_for_html(restored), render.render_comparison_multi([("A", restored), ("B", report)]),
        render.render_for_html_comparison([("A", restored), ("B", report)]),
    ):
        line = next(line for line in output.splitlines() if "🐙 GitHub:" in line)
        assert "1,200 stars" in line and "3 merged" in line and "8 total PRs" in line
        assert note in line
    assert note in "\n".join(render._render_stats(restored))

    # Old captures only have a report time. Keep the UTC report date distinct from an observation.
    repo.metadata.clear()
    restored = schema.report_from_dict(schema.to_dict(report))
    line = render._build_source_footer_lines(restored)[0]
    assert "stars and open issues/PRs at retrieval (report generated 2026-07-14 UTC)" in line
    assert "observed" not in line


def test_multiple_github_observation_days_and_undated_rows_in_a_drill():
    def repo(name, day):
        return schema.SourceItem(
            item_id=name, source="github", title=name, body="", url=f"https://github.com/example/{name}",
            engagement={"stars": 2}, metadata={"repo_counts_observed_on": day},
        )

    older = repo("one", "2026-07-12")
    newer = repo("two", "2026-07-15")
    report = _report(items_by_source={"github": [newer, older]})
    report.generated_at = "2026-07-15T20:00:00Z"
    report.artifacts["drill_history"] = [{"target": "two"}]
    assert "4 stars │ stars observed 2026-07-12 to 2026-07-15 UTC" in render._build_source_footer_lines(report)[0]
    older.engagement["stars"] = 0
    assert "2 stars │ stars observed 2026-07-12 to 2026-07-15 UTC" in render._build_source_footer_lines(report)[0]
    older.metadata["repo_counts_observed_on"] = "unrecorded"
    report.range_to = "2026-07-15"
    line = render._build_source_footer_lines(report)[0]
    assert "stars at retrieval (report generated 2026-07-15 UTC)" in line and "observed" not in line

    # A current-window report keeps its normal footer even when reopened later.
    report.items_by_source["github"] = [newer]
    assert render._build_source_footer_lines(report) == ["🐙 GitHub: 1 item │ 2 stars"]
    newer.engagement = {"merged_prs": 3}
    report.range_to = "2026-07-10"
    assert render._build_source_footer_lines(report) == ["🐙 GitHub: 1 item │ 3 merged"]


def test_github_footer_and_stats_distinguish_missing_and_measured_zero():
    def card(name, kind, counts):
        return schema.SourceItem(
            item_id=name, source="github", title=name, body="", url=f"https://github.com/example/{name}",
            engagement=counts, metadata={"labels": [kind], **(
                {"repo_counts_observed_on": "2026-07-12"} if counts else {}
            )},
        )

    issue = card("thread", "bug", {"reactions": 4})
    issue.metadata["labels"] = "bug-in-recent-push"
    missing = card("push", "recent-push", {})
    zeros = card("project", "project-mode", {"stars": 0, "open_issues": 0})
    partial = card("owned", "own-repo", {"open_issues": 0})
    external = card("other", "external-repo", {})
    legacy = card("legacy", "own-repo", {"stars": 0, "open_issues": 0})
    del legacy.metadata["repo_counts_observed_on"]
    report = _report(items_by_source={"github": [issue]})
    report.generated_at = "2026-07-12T12:00:00Z"
    for items, expected, absent in [
        ([issue], ["4 reactions"], ["unavailable", "0 stars"]),
        ([missing], ["stars unavailable", "open issue/PR count unavailable"], ["0 stars", "observed"]),
        ([zeros], ["0 stars", "0 open issues/PRs", "observed 2026-07-12 UTC"], ["unavailable"]),
        ([partial], ["stars unavailable", "0 open issues/PRs", "open issues/PRs observed"], ["0 stars"]),
        ([external], ["stars unavailable"], ["open issue", "0 stars"]),
        ([legacy], [], ["0 stars", "0 open issues/PRs", "observed"]),
        ([zeros, legacy], ["0 stars", "0 open issues/PRs", "1 of 2 repository cards"],
         ["stars observed", "open issues/PRs observed"]),
        ([issue, missing, zeros], ["0 stars", "0 open issues/PRs", "1 of 2 repository cards"],
         ["1 of 3", "stars unavailable"]),
    ]:
        report.items_by_source["github"] = items
        footer = render._build_source_footer_lines(report)[0]
        assert all(word in footer for word in expected), footer
        assert all(word not in footer for word in absent), footer
        if items != [issue]:
            stats = "\n".join(render._render_stats(report))
            assert all(word in stats for word in expected), stats
        assert footer in render.render_for_html(report)


def test_issue_labels_do_not_claim_repository_counter_coverage():
    repo = schema.SourceItem(
        item_id="selected", source="github", title="Selected project", body="", url="https://github.com/one/tool",
        engagement={"stars": 8, "open_issues": 2}, metadata={"labels": ["project-mode"]},
    )
    for label in ("project-mode", "recent-push", "own-repo", "external-repo"):
        for path, is_pr in (("issues/12", False), ("pull/13", True)):
            issue = schema.SourceItem(
                item_id="discussion", source="github", title="Discussion", body="",
                url=f"https://github.com/one/tool/{path}", container="one/tool", engagement={"comments": 3},
                metadata={"labels": [label], "is_pr": is_pr, "github_stars": {"one/tool": 8}},
            )
            assert not schema.github_repo_counter_fields(issue)
            for items in ([issue], [issue, repo]):
                report = _report(items_by_source={"github": items})
                footer = render._build_source_footer_lines(report)[0]
                assert "unavailable" not in footer and "of 2 repository cards" not in footer
                assert "3 comments" in footer
                if len(items) == 2:
                    assert "8 stars" in footer and "2 open issues/PRs" in footer


def test_raw_results_only_footer_includes_freshness_line():
    """AE3: raw-results-only footer still includes the freshness line.

    When every source returns zero items (so source_lines would be empty and
    body starts empty) but a save_path is provided, the freshness verdict
    must still appear alongside the raw-results line. Without the fix,
    `if freshness_line and body:` would be False because body was empty.
    """
    report = _report(
        items_by_source={},
        source_status={},
    )

    footer = render._render_emoji_footer(report, "/tmp/l30d-scratch/topic-raw.md")
    text = "\n".join(footer)

    assert "🕒" in text
    assert "no usable dated evidence" in text
    assert "Raw results saved to /tmp/l30d-scratch/topic-raw.md" in text


def test_saved_raw_file_footer_is_fenced():
    """A bare footer ends its tree row directly above ``---``, which CommonMark
    reads as a Setext heading underline in the saved raw Markdown file."""
    report = _report(
        items_by_source={"reddit": [_reddit_item()]},
        source_status={
            "reddit": schema.SourceOutcome(source="reddit", state=health.OK, items_returned=1),
        },
    )

    text = render.render_full(report, save_path="/tmp/l30d-scratch/topic-raw.md")
    footer = text[text.index("✅ All agents reported back!") - len("```text\n---\n") :]

    assert footer.startswith("```text\n---\n✅ All agents reported back!\n")
    assert footer.rstrip("\n").endswith(
        "└─ 📎 Raw results saved to /tmp/l30d-scratch/topic-raw.md\n---\n```"
    )
