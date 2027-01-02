"""Regression tests for P1 wave-2 fixes:
- P1-5: Malformed JSON, non-dict, null-collection, and mixed-type sort resilience across source adapters.
- P1-6: Rust/Python ranking parity on signals.is_repo_snapshot().
- P1-8: UTC publication-day boundary consistency across pipeline, rerank, and source adapters.
- P1-9: Deadline/cancellation propagation across pipeline adapters, YouTube _RescueBudget waits, and TikTok comment pool shutdown.

All tests are hermetic, OS-portable, and never touch live network or user credentials.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from lib import (
    arxiv,
    bird_x,
    bluesky,
    devto,
    fxmacrodata,
    grok_x,
    hackernews,
    http,
    instagram,
    juejin,
    linkedin,
    meta_ads,
    news_rss,
    person,
    pinterest,
    pipeline,
    polymarket,
    reddit_listing,
    reddit_shreddit,
    rerank,
    rust_accel,
    schema,
    signals,
    stocktwits,
    subproc,
    techmeme,
    telegram,
    threads,
    tiktok,
    treg,
    trendshift,
    trustpilot,
    truthsocial,
    v2ex,
    xiaohongshu_api,
    youtube_yt,
)


def _dummy_runtime() -> schema.ProviderRuntime:
    return schema.ProviderRuntime(
        reasoning_provider="none",
        planner_model="none",
        rerank_model="none",
    )


def _subquery(source: str, query: str = "acme test") -> schema.SubQuery:
    return schema.SubQuery(
        label="primary",
        search_query=query,
        ranking_query=query,
        sources=[source],
    )


# ---------------------------------------------------------------------------
# P1-5: Malformed JSON, non-dict, null-collection, and mixed-type sort safety
# ---------------------------------------------------------------------------


class TestP15MalformedAdapterPayloads:
    def test_hackernews_handles_non_dict_and_null_children_and_mixed_points(self, monkeypatch):
        monkeypatch.setattr(http, "request", lambda *a, **kw: ["not-a-dict"])
        stories = [{"id": "1", "title": "Story A", "engagement": {"points": 5}}]
        out = hackernews.enrich_top_stories(stories, depth="quick")
        assert out[0]["top_comments"] == []
        assert out[0]["comment_insights"] == []

        monkeypatch.setattr(http, "request", lambda *a, **kw: {"children": None})
        res = hackernews._fetch_item_comments("2")
        assert res == {"comments": [], "comment_insights": []}

        monkeypatch.setattr(
            http,
            "request",
            lambda *a, **kw: {
                "children": [
                    "not-a-dict",
                    {"id": 10, "author": "alice", "text": "hello", "points": "12"},
                    {"id": 11, "author": "bob", "text": "world", "points": 5},
                    {"id": 12, "author": "carol", "text": "bad pts", "points": "nan"},
                    {"id": 13, "author": 123, "text": "non-str author", "points": 1},
                ]
            },
        )
        monkeypatch.setattr(hackernews, "_fetch_hn_kids", lambda *a, **kw: None)
        res = hackernews._fetch_item_comments("3")
        assert [c["author"] for c in res["comments"]] == ["alice", "bob", "carol"]

    def test_bluesky_handles_non_dict_and_null_posts(self, monkeypatch):
        monkeypatch.setattr(bluesky, "_create_session", lambda *a, **kw: ("tok", None, None))
        cfg = {"BSKY_HANDLE": "h.bsky.social", "BSKY_APP_PASSWORD": "xxxx-xxxx-xxxx-xxxx"}

        monkeypatch.setattr(http, "request", lambda *a, **kw: {"posts": None})
        res = bluesky.search_bluesky("ai", "2026-06-01", "2026-07-01", config=cfg)
        assert isinstance(res.get("posts"), list)
        assert res["posts"] == []

        monkeypatch.setattr(http, "request", lambda *a, **kw: ["not-a-dict"])
        res_list = bluesky.search_bluesky("ai", "2026-06-01", "2026-07-01", config=cfg)
        assert res_list["posts"] == []
        assert "non-object" in res_list.get("error", "")
        assert bluesky.parse_bluesky_response(["not-a-dict"]) == []  # type: ignore[arg-type]

    def test_polymarket_handles_non_dict_response_and_events(self, monkeypatch):
        monkeypatch.setattr(polymarket, "_search_term", lambda *a, **kw: ["not-a-dict"])
        events: dict = {}
        errors: list[str] = []
        polymarket._run_searches(["btc"], 10, events, errors)
        assert events == {}
        assert any("non-object" in err for err in errors)

        monkeypatch.setattr(
            polymarket,
            "_search_term",
            lambda *a, **kw: {"events": ["bad", {"id": "e1", "closed": False}]},
        )
        events2: dict = {}
        errors2: list[str] = []
        polymarket._run_searches(["btc"], 10, events2, errors2)
        assert list(events2.keys()) == ["e1"]

    def test_youtube_sc_handles_unix_timestamp_mixed_views_and_non_dict(self, monkeypatch):
        monkeypatch.setattr(
            youtube_yt,
            "_sc_youtube_search",
            lambda kw, tok: [
                "not-a-dict",
                {"id": "dQw4w9WgXcQ", "title": "A", "published_at": 1780000000, "view_count": "1,200"},
                {"id": "abcDEF12345", "title": "B", "published_at": "2026-06-15", "view_count": 500},
                {"id": "xyzXYZ12345", "title": "C", "published_at": "2026-06-16", "view_count": True},
            ],
        )
        res = youtube_yt.search_youtube_sc(
            "test", "2026-05-01", "2026-07-01", depth="quick", token="dummy-sc-key"
        )
        items = res["items"]
        assert len(items) == 3
        assert [it["engagement"]["views"] for it in items] == [1200, 500, 0]
        assert items[0]["date"] == "2026-05-28"

    def test_youtube_sc_helpers_handle_non_dict_json(self, monkeypatch):
        monkeypatch.setattr(http, "get", lambda *a, **kw: ["not-a-dict"])
        assert youtube_yt._sc_youtube_search("test", "dummy-sc-key") == []
        assert youtube_yt._sc_fetch_transcript("dQw4w9WgXcQ", "dummy-sc-key") is None

    def test_pinterest_handles_non_dict_and_mixed_save_counts(self, monkeypatch):
        monkeypatch.setattr(
            http,
            "get",
            lambda *a, **kw: {
                "pins": [
                    {"id": "1", "description": "a", "save_count": "42"},
                    {"id": "2", "description": "b", "save_count": 0},
                    {"id": "3", "description": "c", "save_count": True},
                ]
            },
        )
        res = pinterest.search_pinterest("design", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert len(res["items"]) == 3
        assert [it["engagement"]["saves"] for it in res["items"]] == [42, 0, 0]

        monkeypatch.setattr(http, "get", lambda *a, **kw: ["not-a-dict"])
        res_bad = pinterest.search_pinterest("design", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert res_bad["items"] == []
        assert "non-object" in res_bad.get("error", "")

        monkeypatch.setattr(http, "get", lambda *a, **kw: {"pins": "not-a-list"})
        res_str = pinterest.search_pinterest("design", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert res_str["items"] == []

    def test_truthsocial_handles_non_dict_null_statuses_and_bad_accounts(self, monkeypatch):
        cfg = {"TRUTHSOCIAL_TOKEN": "dummy-token"}
        monkeypatch.setattr(http, "request", lambda *a, **kw: {"statuses": None})
        res = truthsocial.search_truthsocial("ai", "2026-06-01", "2026-07-01", config=cfg)
        assert res["statuses"] == []

        monkeypatch.setattr(http, "request", lambda *a, **kw: ["not-a-dict"])
        res_bad = truthsocial.search_truthsocial("ai", "2026-06-01", "2026-07-01", config=cfg)
        assert res_bad["statuses"] == []
        assert "non-object" in res_bad.get("error", "")

        parsed = truthsocial.parse_truthsocial_response(
            {
                "statuses": [
                    "not-a-dict",
                    {
                        "content": "<p>Hello</p>",
                        "account": "not-a-dict",
                        "favourites_count": "15",
                        "reblogs_count": "bad",
                        "replies_count": True,
                        "url": "https://truthsocial.com/@a/1",
                        "created_at": "2026-06-15T12:00:00Z",
                    },
                ]
            }
        )
        assert len(parsed) == 1
        assert parsed[0]["engagement"] == {"likes": 15, "reposts": 0, "replies": 0}
        assert truthsocial.parse_truthsocial_response({"statuses": None}) == []  # type: ignore[arg-type]

    def test_tiktok_handles_non_dict_null_aweme_info_and_mixed_views(self, monkeypatch):
        monkeypatch.setattr(
            http,
            "get",
            lambda *a, **kw: {"search_item_list": [{"aweme_info": None}, "bad-entry"]},
        )
        res = tiktok.search_tiktok("ai", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert res["items"] == []

        monkeypatch.setattr(http, "get", lambda *a, **kw: ["not-a-dict"])
        res_bad = tiktok.search_tiktok("ai", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert res_bad["items"] == []
        assert "non-object" in res_bad.get("error", "")
        assert tiktok._hashtag_search("ai", "dummy-tok") == []
        assert tiktok._profile_videos("alice", "dummy-tok") == []

        monkeypatch.setattr(
            http,
            "get",
            lambda *a, **kw: {
                "search_item_list": [
                    {"aweme_info": {"aweme_id": "1", "desc": "a", "statistics": {"play_count": "500"}}},
                    {"aweme_info": {"aweme_id": "2", "desc": "b", "statistics": {"play_count": 100}}},
                ]
            },
        )
        res_sorted = tiktok.search_tiktok("ai", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert [it["engagement"]["views"] for it in res_sorted["items"]] == [500, 100]

    def test_instagram_handles_non_dict_and_mixed_views(self, monkeypatch):
        monkeypatch.setattr(instagram, "_get_reels_search", lambda *a, **kw: ["not-a-dict"])
        res = instagram.search_instagram("ai", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert res["items"] == []
        assert "non-object" in res.get("error", "")

        monkeypatch.setattr(http, "get", lambda *a, **kw: ["not-a-dict"])
        assert instagram._user_reels("alice", "dummy-tok") == []

        monkeypatch.setattr(
            instagram,
            "_get_reels_search",
            lambda *a, **kw: {
                "reels": [
                    {"id": "1", "code": "aa", "caption": {"text": None}, "play_count": "900"},
                    {"id": "2", "code": "bb", "caption": "hi", "play_count": 200},
                ]
            },
        )
        res_ok = instagram.search_instagram("ai", "2026-06-01", "2026-07-01", token="dummy-tok")
        assert [it["engagement"]["views"] for it in res_ok["items"]] == [900, 200]

    def test_bird_x_handles_non_dict_author_and_non_str_handle(self):
        parsed = bird_x.parse_bird_response(
            {
                "tweets": [
                    {
                        "id": "1",
                        "url": "https://x.com/a/status/1",
                        "author": "plain_str",
                        "text": "hi",
                    },
                    {
                        "id": "2",
                        "author": "plain_str",
                        "text": "no url and non-dict author",
                    },
                    {
                        "id": "3",
                        "url": "https://x.com/b/status/3",
                        "author": None,
                        "author_handle": 12345,
                        "text": "numeric handle",
                    },
                ]
            }
        )
        assert len(parsed) == 2
        assert parsed[0]["author_handle"] == ""
        assert parsed[1]["author_handle"] == "12345"


# ---------------------------------------------------------------------------
# P1-6: Rust/Python ranking parity on signals.is_repo_snapshot()
# ---------------------------------------------------------------------------


class TestP16RustPythonRepoSnapshotParity:
    def test_item_to_rust_signal_emits_url_based_is_repo_snapshot(self):
        repo_no_stars = schema.SourceItem(
            item_id="gh1",
            source="github",
            title="acme/widget",
            body="Great repo",
            url="https://github.com/acme/widget",
            published_at="2026-06-20",
            engagement={"reactions": 50, "comments": 10},
            metadata={},
        )
        issue_with_stars = schema.SourceItem(
            item_id="gh2",
            source="github",
            title="Fix bug",
            body="Issue body",
            url="https://github.com/acme/widget/issues/42",
            published_at="2026-06-20",
            engagement={"reactions": 50, "comments": 10, "stars": 999},
            metadata={},
        )
        assert signals._item_to_rust_signal(repo_no_stars)["is_repo_snapshot"] is True
        assert signals._item_to_rust_signal(issue_with_stars)["is_repo_snapshot"] is False

    def test_rust_python_parity_github_repo_snapshot(self, monkeypatch):
        repo_root = Path(__file__).resolve().parents[1]
        bin_name = "last30days-core.exe" if sys.platform == "win32" else "last30days-core"
        local_release_bin = repo_root / "rust" / "target" / "release" / bin_name
        overrode_bin = False
        if local_release_bin.is_file():
            monkeypatch.setenv("LAST30DAYS_RUST_BIN", str(local_release_bin))
            rust_accel.shutdown()
            overrode_bin = True
        if not rust_accel.is_available():
            pytest.skip("Rust accelerator binary not installed")

        def _make_pair() -> list[schema.SourceItem]:
            return [
                schema.SourceItem(
                    item_id="gh1",
                    source="github",
                    title="acme/widget",
                    body="Great repo",
                    url="https://github.com/acme/widget",
                    published_at="2026-06-20",
                    engagement={"reactions": 50, "comments": 10},
                    metadata={},
                ),
                schema.SourceItem(
                    item_id="gh2",
                    source="github",
                    title="Fix bug in widget",
                    body="Issue body",
                    url="https://github.com/acme/widget/issues/42",
                    published_at="2026-06-20",
                    engagement={"reactions": 50, "comments": 10, "stars": 999},
                    metadata={},
                ),
            ]

        try:
            monkeypatch.setenv("LAST30DAYS_ENGINE", "python")
            py_out = signals.annotate_stream(
                _make_pair(), "widget", "balanced_recent", reference_date="2026-07-01"
            )
            py_by_id = {it.item_id: (it.engagement_score, it.local_rank_score) for it in py_out}
            assert py_by_id["gh1"][0] is None
            assert py_by_id["gh2"][0] is not None

            monkeypatch.setenv("LAST30DAYS_ENGINE", "rust")
            rust_out = signals.annotate_stream(
                _make_pair(), "widget", "balanced_recent", reference_date="2026-07-01"
            )
            rust_by_id = {it.item_id: (it.engagement_score, it.local_rank_score) for it in rust_out}

            assert [it.item_id for it in rust_out] == [it.item_id for it in py_out]
            assert rust_by_id["gh1"][0] == py_by_id["gh1"][0] is None
            assert rust_by_id["gh2"][0] == py_by_id["gh2"][0]
            assert rust_by_id["gh1"][1] == pytest.approx(py_by_id["gh1"][1], abs=1e-9)
            assert rust_by_id["gh2"][1] == pytest.approx(py_by_id["gh2"][1], abs=1e-9)
        finally:
            if overrode_bin:
                rust_accel.shutdown()


# ---------------------------------------------------------------------------
# P1-8: Systematic UTC publication-day boundary consistency
# ---------------------------------------------------------------------------


class TestP18UtcPublicationDayBoundaries:
    TS_PLUS = "2026-11-25T00:30:00+02:00"  # UTC: 2026-11-24T22:30:00Z
    TS_MINUS = "2026-11-24T23:30:00-02:00"  # UTC: 2026-11-25T01:30:00Z

    def test_reddit_and_x_parsers_convert_offsets_to_utc_day(self):
        assert reddit_listing._to_date(self.TS_PLUS) == "2026-11-24"
        assert reddit_listing._to_date(self.TS_MINUS) == "2026-11-25"
        assert reddit_shreddit._iso_to_date(self.TS_PLUS) == "2026-11-24"
        assert reddit_shreddit._iso_to_date(self.TS_MINUS) == "2026-11-25"

        assert grok_x._parse_date(self.TS_PLUS) == "2026-11-24"
        assert grok_x._parse_date(self.TS_MINUS) == "2026-11-25"
        assert grok_x._parse_date("Wed Nov 25 00:30:00 +0200 2026") == "2026-11-24"

        bird_iso = bird_x.parse_bird_response(
            {"tweets": [{"id": "1", "url": "https://x.com/a/status/1", "createdAt": self.TS_PLUS, "text": "x"}]}
        )
        assert bird_iso[0]["date"] == "2026-11-24"
        bird_rfc = bird_x.parse_bird_response(
            {
                "tweets": [
                    {
                        "id": "2",
                        "url": "https://x.com/a/status/2",
                        "createdAt": "Wed Nov 25 00:30:00 +0200 2026",
                        "text": "x",
                    }
                ]
            }
        )
        assert bird_rfc[0]["date"] == "2026-11-24"

    def test_social_and_news_adapters_convert_offsets_to_utc_day(self, monkeypatch):
        assert truthsocial._parse_date({"created_at": self.TS_PLUS}) == "2026-11-24"
        assert truthsocial._parse_date({"created_at": self.TS_MINUS}) == "2026-11-25"

        assert devto._published({"published_at": self.TS_PLUS}) == "2026-11-24"
        devto_items = devto.parse_devto_response(
            {"articles": [{"id": 1, "title": "t", "url": "https://dev.to/a/1", "published_at": self.TS_PLUS}]}
        )
        assert devto_items[0]["date"] == "2026-11-24"

        assert linkedin._coerce_date(self.TS_PLUS).isoformat() == "2026-11-24"
        assert linkedin._parse_date(self.TS_PLUS) == "2026-11-24"
        assert linkedin._parse_date(self.TS_MINUS) == "2026-11-25"

        assert meta_ads.launch_date({"start_date_string": self.TS_PLUS}) == "2026-11-24"
        ad_item = meta_ads.build_item(
            {"ad_archive_id": "1", "start_date_string": self.TS_PLUS, "end_date_string": self.TS_MINUS},
            {"id": "p1", "name": "Acme"},
        )
        assert ad_item["date"] == "2026-11-24"
        assert ad_item["ended_on"] == "2026-11-25"

        st_msgs = [{"id": "1", "body": "$ACME", "created_at": self.TS_PLUS, "user": {"username": "u"}}]
        kept = stocktwits._filter_by_date(st_msgs, "2026-11-01", "2026-11-24")
        assert len(kept) == 1
        assert stocktwits.parse_stocktwits_response({"messages": st_msgs, "symbols": ["ACME"]})[0]["date"] == "2026-11-24"
        assert stocktwits._filter_by_date(
            [{"id": "2", "body": "$ACME", "created_at": self.TS_MINUS}], "2026-11-01", "2026-11-24"
        ) == []

        v2ex_items = v2ex.parse_v2ex_response(
            {"topics": [{"id": 1, "title": "t", "created": "2026-11-25T02:00:00+08:00"}]}
        )
        assert v2ex_items[0]["date"] == "2026-11-24"

        monkeypatch.setattr(
            youtube_yt,
            "_sc_youtube_search",
            lambda kw, tok: [{"id": "dQw4w9WgXcQ", "title": "A", "published_at": self.TS_PLUS, "view_count": 100}],
        )
        yt_res = youtube_yt.search_youtube_sc("test", "2026-11-01", "2026-11-24", depth="quick", token="tok")
        assert yt_res["items"][0]["date"] == "2026-11-24"

        pm_event = {
            "id": "ev1",
            "title": "Acme launch",
            "slug": "acme-launch",
            "updatedAt": self.TS_PLUS,
            "volume1mo": 100000,
            "liquidity": 50000,
            "markets": [
                {
                    "id": "m1",
                    "question": "Will Acme launch?",
                    "active": True,
                    "closed": False,
                    "liquidity": 50000,
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.6", "0.4"]',
                    "endDate": self.TS_PLUS,
                }
            ],
        }
        pm_items = polymarket.parse_polymarket_response({"events": [pm_event]}, topic="Acme")
        assert pm_items[0]["date"] == "2026-11-24"
        assert pm_items[0]["end_date"] == "2026-11-24"
        assert polymarket._days_to_close({"endDate": self.TS_PLUS}, {}, "2026-11-24") == 0

    def test_pipeline_and_rerank_use_utc_publication_day(self):
        item_plus = schema.SourceItem(
            item_id="p1",
            source="x",
            title="t",
            body="b",
            url="https://x.com/a/status/1",
            author="alice",
            published_at=self.TS_PLUS,
        )
        item_minus = schema.SourceItem(
            item_id="p2",
            source="x",
            title="t",
            body="b",
            url="https://x.com/a/status/2",
            author="alice",
            published_at=self.TS_MINUS,
        )
        assert (
            pipeline._first_party_in_window(
                {"x": [item_plus, item_minus]},
                x_handle="alice",
                github_person=False,
                from_date="2026-11-01",
                to_date="2026-11-24",
            )
            == 1
        )

        # 2026-11-24 vs 2026-12-01 is age 7 ("building"), NOT age 6 ("new-this-week")
        assert pipeline._discovery_momentum([item_plus], "2026-12-01") == "building"
        assert pipeline._discovery_momentum([item_minus], "2026-12-01") == "new-this-week"

        pctx = person.PersonContext(
            full_name="Alice",
            feed_posts=[
                {"url": "https://example.com/1", "date": self.TS_PLUS},
                {"url": "https://example.com/2", "date": self.TS_MINUS},
            ],
        )
        assert (
            pipeline._settle_feed_posts(
                pctx, [], from_date="2026-11-01", to_date="2026-11-24"
            )
            == 1
        )

        aged = schema.SourceItem(
            item_id="r1",
            source="reddit",
            title="t",
            body="b",
            url="https://reddit.com/r/x/1",
            published_at=self.TS_PLUS,
            engagement={"score": 100},
        )
        utc = schema.SourceItem(
            item_id="r2",
            source="reddit",
            title="t",
            body="b",
            url="https://reddit.com/r/x/2",
            published_at="2026-11-24T22:30:00Z",
            engagement={"score": 100},
        )
        assert rerank._weighted_discovery_signal(aged, as_of_date="2026-12-01") == (
            rerank._weighted_discovery_signal(utc, as_of_date="2026-12-01")
        )


# ---------------------------------------------------------------------------
# P1-9: Deadlines, cancellations, YouTube rescue wait, TikTok pool shutdown
# ---------------------------------------------------------------------------


class TestP19DeadlinesAndCancellation:
    def test_youtube_rescue_budget_does_not_spend_after_lane_deadline(self, monkeypatch, tmp_path):
        budget = youtube_yt._RescueBudget(limit=1)
        assert budget.reserve() is True

        sc_called = threading.Event()
        monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
        monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", lambda *a, **kw: "")
        monkeypatch.setattr(
            youtube_yt, "_sc_fetch_transcript", lambda vid, tok: (sc_called.set(), "paid")[1]
        )

        return_deadline = time.monotonic() + 0.08
        done = threading.Event()

        def worker() -> None:
            tok = youtube_yt._sc_spend_limit.set(
                youtube_yt._SCSpendLimit(lambda: False, None, return_deadline + 10.0, return_deadline)
            )
            try:
                youtube_yt.fetch_transcript(
                    "dQw4w9WgXcQ", str(tmp_path), status={}, token="sc_key", rescue_budget=budget
                )
            finally:
                youtube_yt._sc_spend_limit.reset(tok)
            done.set()

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        assert done.wait(timeout=2.0), "reserve() blocked indefinitely past return_deadline"
        budget.settle(filled=False)
        assert not sc_called.is_set()

    def test_youtube_rescue_budget_unblocks_promptly_on_cancel(self):
        budget = youtube_yt._RescueBudget(limit=1)
        assert budget.reserve() is True
        cancel = threading.Event()
        result: list[bool] = []
        done = threading.Event()

        def worker() -> None:
            tok = youtube_yt._sc_spend_limit.set(
                youtube_yt._SCSpendLimit(lambda: cancel.is_set(), cancel, None, None)
            )
            try:
                result.append(budget.reserve())
            finally:
                youtube_yt._sc_spend_limit.reset(tok)
            done.set()

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        time.sleep(0.05)
        cancel.set()
        assert done.wait(timeout=1.5), "reserve() did not wake up on cancel"
        assert result == [False]
        budget.settle(filled=False)

    def test_tiktok_enrich_with_comments_returns_promptly_on_deadline_exceeded(self, monkeypatch):
        slow_started = threading.Event()
        release_slow = threading.Event()
        slow_finished = threading.Event()

        def fake_fetch(post_url, token, max_comments=5, *, deadline=None, cancel=None, creator=""):
            if "fast-timeout" in post_url:
                assert slow_started.wait(timeout=2.0), "slow sibling never started"
                raise http.DeadlineExceeded()
            try:
                slow_started.set()
                release_slow.wait(timeout=5.0)
                return [{"text": "late-public-comment"}]
            finally:
                slow_finished.set()

        monkeypatch.setattr(tiktok, "_fetch_post_comments", fake_fetch)
        slow_item = {"url": "https://www.tiktok.com/@b/video/slow-sibling", "engagement": {"views": 100}}
        items = [
            {"url": "https://www.tiktok.com/@a/video/fast-timeout", "engagement": {"views": 200}},
            slow_item,
        ]

        start = time.monotonic()
        try:
            with pytest.raises(http.DeadlineExceeded):
                tiktok.enrich_with_comments(items, token="dummy-tok", max_posts=2)
            elapsed = time.monotonic() - start
            # Simulate a paid fallback populating top_comments after DeadlineExceeded returns.
            slow_item["top_comments"] = [{"text": "paid-fallback-comment"}]
        finally:
            release_slow.set()

        assert elapsed < 1.5, f"enrich_with_comments blocked on slow sibling ({elapsed:.2f}s)"
        assert slow_finished.wait(timeout=2.0), "slow worker did not finish after release"
        time.sleep(0.05)
        assert slow_item["top_comments"] == [{"text": "paid-fallback-comment"}]

    def test_tiktok_late_worker_does_not_attach_comments_after_deadline_exceeded(self, monkeypatch):
        slow_started = threading.Event()
        release_slow = threading.Event()
        slow_finished = threading.Event()

        def fake_fetch(post_url, token, max_comments=5, *, deadline=None, cancel=None, creator=""):
            if "fast-timeout" in post_url:
                assert slow_started.wait(timeout=2.0), "slow sibling never started"
                raise http.DeadlineExceeded()
            try:
                slow_started.set()
                release_slow.wait(timeout=5.0)
                return [{"text": "late-public-comment"}]
            finally:
                slow_finished.set()

        monkeypatch.setattr(tiktok, "_fetch_post_comments", fake_fetch)
        slow_item = {"url": "https://www.tiktok.com/@b/video/slow-sibling", "engagement": {"views": 100}}
        items = [
            {"url": "https://www.tiktok.com/@a/video/fast-timeout", "engagement": {"views": 200}},
            slow_item,
        ]

        try:
            with pytest.raises(http.DeadlineExceeded):
                tiktok.enrich_with_comments(items, token="dummy-tok", max_posts=2)
        finally:
            release_slow.set()

        assert slow_finished.wait(timeout=2.0)
        time.sleep(0.05)
        assert "top_comments" not in slow_item

    def test_bluesky_inflight_auth_wait_honors_cancel(self):
        inflight = bluesky._InflightAuth(event=threading.Event())
        cancel = threading.Event()
        cancel.set()
        start = time.monotonic()
        ok = bluesky._wait_for_inflight_auth(inflight, cancel=cancel)
        assert ok is False
        assert time.monotonic() - start < 0.5

    def test_stocktwits_interpage_wait_unblocks_on_cancel(self, monkeypatch):
        cancel = threading.Event()
        pages = [
            {"messages": [{"id": "1", "body": "$AAPL hi"}], "cursor": {"more": True, "max": "c1"}},
            {"messages": [{"id": "2", "body": "$AAPL next"}], "cursor": {"more": False}},
        ]
        idx = {"n": 0}

        def fake_get_json(url, timeout=20, *, deadline=None, cancel=None):
            res = pages[idx["n"]]
            idx["n"] += 1
            # Cancel before inter-page sleep runs
            if cancel is not None:
                cancel.set()
            return res

        monkeypatch.setattr(stocktwits, "_get_json", fake_get_json)
        start = time.monotonic()
        res = stocktwits.search_stocktwits("AAPL", depth="default", cancel=cancel)
        elapsed = time.monotonic() - start
        assert idx["n"] == 1
        assert elapsed < 0.5
        assert "error" in res

    @pytest.mark.parametrize(
        ("source", "query", "extra_config", "stub_kind"),
        [
            ("linkedin", "acme ai", {"SCRAPECREATORS_API_KEY": "dummy-sc"}, "http_get"),
            ("telegram", "acme ai", {"SCRAPECREATORS_API_KEY": "dummy-sc", "TELEGRAM_SOURCES": "chan1"}, "http_get"),
            ("pinterest", "acme ai", {"SCRAPECREATORS_API_KEY": "dummy-sc"}, "http_get"),
            ("meta_ads", "Acme", {"SCRAPECREATORS_API_KEY": "dummy-sc"}, "http_get"),
            ("threads", "acme ai", {"SCRAPECREATORS_API_KEY": "dummy-sc"}, "http_get"),
            ("hackernews", "acme ai", {}, "http_request"),
            ("devto", "acme ai", {"_devto_tags": ["python"]}, "http_request"),
            ("v2ex", "acme ai", {}, "http_request"),
            ("juejin", "acme ai", {}, "http_request"),
            ("fxmacrodata", "Fed rate decision USD", {}, "http_get"),
            ("stocktwits", "$AAPL earnings", {}, "http_request"),
            ("arxiv", "transformer scaling", {}, "subproc"),
            ("techmeme", "OpenAI launch", {}, "subproc"),
            ("news_rss", "Anthropic safety", {}, "subproc"),
            ("trustpilot", "Stripe", {}, "subproc"),
            ("bluesky", "acme ai", {"BSKY_HANDLE": "h.bsky.social", "BSKY_APP_PASSWORD": "xxxx-xxxx-xxxx-xxxx"}, "http_request"),
            ("truthsocial", "acme ai", {"TRUTHSOCIAL_TOKEN": "dummy-ts"}, "http_request"),
            ("trendshift", "acme/widget", {}, "http_get_text"),
            ("polymarket", "Fed rate", {}, "http_request"),
            ("xiaohongshu", "matcha", {"XIAOHONGSHU_API_BASE": "http://localhost:18060"}, "http_get"),
        ],
    )
    def test_pipeline_forwards_deadline_and_cancel_to_underlying_io(
        self, monkeypatch, source, query, extra_config, stub_kind
    ):
        monkeypatch.setattr(arxiv, "_is_available", lambda: True)
        monkeypatch.setattr(techmeme, "_is_available", lambda: True)
        monkeypatch.setattr(news_rss, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_harvest_allowed", lambda _cfg: True)
        bluesky._reset_session_cache()

        seen: list[dict] = []

        def fake_http_get(*args, **kwargs):
            seen.append({"fn": "http.get", "deadline": kwargs.get("deadline_monotonic"), "cancel": kwargs.get("cancel")})
            raise http.DeadlineExceeded()

        def fake_http_request(*args, **kwargs):
            seen.append({"fn": "http.request", "deadline": kwargs.get("deadline_monotonic"), "cancel": kwargs.get("cancel")})
            raise http.DeadlineExceeded()

        def fake_http_get_text(*args, **kwargs):
            seen.append({"fn": "http.get_text", "deadline": kwargs.get("deadline_monotonic"), "cancel": kwargs.get("cancel")})
            return None

        def fake_subproc(*args, **kwargs):
            seen.append({"fn": "subproc", "deadline": kwargs.get("deadline_monotonic"), "cancel": kwargs.get("cancel")})
            raise subproc.SubprocTimeout("deadline")

        monkeypatch.setattr(http, "get", fake_http_get)
        monkeypatch.setattr(http, "post", fake_http_get)
        monkeypatch.setattr(http, "request", fake_http_request)
        monkeypatch.setattr(http, "get_text", fake_http_get_text)
        monkeypatch.setattr(subproc, "run_with_timeout", fake_subproc)

        cancel = threading.Event()
        expected_deadline = time.monotonic() + 25.0
        cfg = {
            **extra_config,
            "_enrich_cancel": cancel,
            "_research_deadline": expected_deadline,
        }
        try:
            pipeline._retrieve_stream_impl(
                topic=query,
                raw_topic=query,
                subquery=_subquery(source, query),
                source=source,
                config=cfg,
                depth="quick",
                date_range=("2026-06-01", "2026-07-01"),
                runtime=_dummy_runtime(),
                mock=False,
            )
        except http.DeadlineExceeded:
            assert source == "xiaohongshu"

        assert seen, f"Adapter {source!r} never reached underlying I/O (expected {stub_kind})"
        first = seen[0]
        assert first["cancel"] is cancel, f"{source!r} dropped cancel event: {first}"
        assert isinstance(first["deadline"], float), f"{source!r} dropped deadline_monotonic: {first}"
        assert first["deadline"] <= expected_deadline + 1e-6, (
            f"{source!r} exceeded research deadline: {first['deadline']} > {expected_deadline}"
        )

    def test_adapters_abort_directly_when_cancelled_or_past_deadline(self, monkeypatch):
        monkeypatch.setattr(arxiv, "_is_available", lambda: True)
        monkeypatch.setattr(techmeme, "_is_available", lambda: True)
        monkeypatch.setattr(news_rss, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_harvest_allowed", lambda _cfg: True)
        bluesky._reset_session_cache()

        fail = mock.Mock(side_effect=AssertionError("Adapter performed I/O after cancel/expiry"))
        monkeypatch.setattr(http, "request", fail)
        monkeypatch.setattr(http, "get", fail)
        monkeypatch.setattr(http, "post", fail)
        monkeypatch.setattr(http, "get_text", fail)
        monkeypatch.setattr(subproc, "run_with_timeout", fail)

        cancelled = threading.Event()
        cancelled.set()
        expired = time.monotonic() - 1.0

        for kw in ({"cancel": cancelled}, {"deadline": expired}):
            assert linkedin.search_linkedin("ai", "2026-06-01", "2026-07-01", token="tok", **kw)["posts"] == []
            assert telegram.search_telegram("ai", "2026-06-01", "2026-07-01", token="tok", config={"TELEGRAM_SOURCES": "c1"}, **kw)["items"] == []
            assert pinterest.search_pinterest("ai", "2026-06-01", "2026-07-01", token="tok", **kw)["items"] == []
            assert meta_ads.search_meta_ads("Acme", "2026-06-01", "2026-07-01", token="tok", **kw)["ads"] == []
            assert threads.search_threads("ai", "2026-06-01", "2026-07-01", token="tok", **kw)["items"] == []
            assert hackernews.search_hackernews("ai", "2026-06-01", "2026-07-01", **kw)["hits"] == []
            assert hackernews.enrich_top_stories([{"id": "1", "engagement": {"points": 5}}], **kw)[0].get("top_comments") is None
            assert devto.search_devto("ai", "2026-06-01", "2026-07-01", tags=["python"], **kw)["articles"] == []
            assert v2ex.search_v2ex("ai", "2026-06-01", "2026-07-01", **kw)["topics"] == []
            assert juejin.search_juejin("ai", "2026-06-01", "2026-07-01", **kw)["articles"] == []
            assert fxmacrodata.search_fxmacrodata("Fed USD", "2026-06-01", "2026-07-01", **kw)["releases"] == []
            assert stocktwits.search_stocktwits("$AAPL earnings", "2026-06-01", "2026-07-01", **kw)["messages"] == []
            assert arxiv.search_arxiv("transformers", "2026-06-01", "2026-07-01", **kw)["results"] == []
            assert techmeme.search_techmeme("OpenAI", "2026-06-01", "2026-07-01", **kw)["results"] == []
            assert news_rss.search_news_rss("Anthropic", "2026-06-01", "2026-07-01", **kw)["results"] == []
            assert trustpilot.search_trustpilot("Stripe", "2026-06-01", "2026-07-01", **kw)["results"] == []
            assert bluesky.search_bluesky("ai", "2026-06-01", "2026-07-01", config={"BSKY_HANDLE": "h.bsky.social", "BSKY_APP_PASSWORD": "xxxx-xxxx-xxxx-xxxx"}, **kw)["posts"] == []
            assert truthsocial.search_truthsocial("ai", "2026-06-01", "2026-07-01", config={"TRUTHSOCIAL_TOKEN": "tok"}, **kw)["statuses"] == []
            assert trendshift.fetch_trendshift("acme/widget", "2026-06-01", "2026-07-01", **kw)[0] == []
            if "cancel" in kw:
                assert polymarket.search_polymarket("Fed rate", "2026-06-01", "2026-07-01", **kw)["events"] == []
            with pytest.raises(http.DeadlineExceeded):
                xiaohongshu_api.search_feeds("matcha", "2026-06-01", "2026-07-01", "http://localhost:18060", **kw)

        fail.assert_not_called()

    def test_threads_api_and_browser_helper_honor_enrich_cancel(self, monkeypatch):
        cancel = threading.Event()
        cancel.set()
        fail = mock.Mock(side_effect=AssertionError("should not invoke I/O after cancel"))
        monkeypatch.setattr(http, "get", fail)
        monkeypatch.setattr(subproc, "run_with_timeout", fail)

        cfg = {
            "THREADS_ACCESS_TOKEN": "dummy-user-token",
            "THREADS_APP_TOKEN": "dummy-app-token",
            "_enrich_cancel": cancel,
            "_research_deadline": time.monotonic() + 30.0,
        }
        kw_res = threads.keyword_search("ai", "2026-06-01", "2026-07-01", 10, cfg, time.monotonic() + 30.0, cancel)
        assert kw_res["posts"] == []
        assert "cancel" in kw_res.get("error", "").lower()

        trend_res = threads.matching_trend("ai", cfg, time.monotonic() + 30.0, cancel)
        assert trend_res["trend"] is None
        assert "cancel" in trend_res.get("error", "").lower()

        helper_res = threads._run_helper(
            ["python3", "helper.py"],
            {"timeout": 10, "modes": "recent", "scrolls": 0, "queries": ["ai"]},
            cfg,
        )
        assert "cancel" in helper_res.get("error", "").lower()
        fail.assert_not_called()

    def test_linkedin_enrich_articles_respects_cancel_and_deadline(self, monkeypatch):
        fail = mock.Mock(side_effect=AssertionError("should not call search_profile when cancelled/expired"))
        monkeypatch.setattr(linkedin, "search_profile", fail)

        items = [
            {
                "author": "Jane Doe",
                "author_url": "https://www.linkedin.com/in/janedoe",
            }
        ]
        cancel = threading.Event()
        cancel.set()
        assert linkedin.enrich_articles(items, "Jane Doe", "dummy-tok", cancel=cancel) == []
        assert linkedin.enrich_articles(items, "Jane Doe", "dummy-tok", deadline=time.monotonic() - 1.0) == []
        fail.assert_not_called()

    def test_linkedin_treg_search_cancel_mid_free_call_blocks_paid_fallback(self, monkeypatch):
        monkeypatch.setattr(treg, "FREE_ROUTES", frozenset({treg.LINKEDIN_SEARCH, treg.POSTS}))
        cancel = threading.Event()
        calls: list[tuple[str, Any]] = []

        def fake_request(method, url, **kwargs):
            calls.append((url, kwargs.get("cancel")))
            # Cancel while the free call is in flight and treg refuses the free route.
            cancel.set()
            raise http.HTTPError(
                "free limit",
                status_code=403,
                headers={"X-Treg-Error-Code": "sponsored_daily_limit"},
            )

        monkeypatch.setattr(http, "request", fake_request)
        cfg: dict[str, Any] = {"TREG_API_KEY": "dummy-treg-key"}
        res = linkedin.search_linkedin_treg(
            "acme ai",
            "2026-06-01",
            "2026-07-01",
            cfg,
            deadline_monotonic=time.monotonic() + 20.0,
            cancel=cancel,
        )
        assert res["posts"] == []
        assert "error" in res
        assert len(calls) == 1, f"paid fallback ran after mid-flight cancel: {calls}"
        assert calls[0][0].endswith(treg.FREE_SUFFIX)
        assert calls[0][1] is cancel

    def test_linkedin_treg_enrich_author_posts_cancel_mid_free_call_blocks_paid_fallback(self, monkeypatch):
        monkeypatch.setattr(treg, "FREE_ROUTES", frozenset({treg.LINKEDIN_SEARCH, treg.POSTS}))
        cancel = threading.Event()
        calls: list[tuple[str, Any]] = []

        def fake_request(method, url, **kwargs):
            calls.append((url, kwargs.get("cancel")))
            cancel.set()
            raise http.HTTPError(
                "free limit",
                status_code=403,
                headers={"X-Treg-Error-Code": "sponsored_daily_limit"},
            )

        monkeypatch.setattr(http, "request", fake_request)
        cfg: dict[str, Any] = {"TREG_API_KEY": "dummy-treg-key"}
        items = [
            {
                "author": "Jane Doe",
                "author_url": "https://www.linkedin.com/in/janedoe",
                "url": "https://www.linkedin.com/posts/janedoe_1",
            }
        ]
        out = linkedin.enrich_author_posts_treg(
            items,
            "Jane Doe",
            cfg,
            from_date="2026-06-01",
            to_date="2026-07-01",
            deadline_monotonic=time.monotonic() + 20.0,
            cancel=cancel,
        )
        assert out == []
        assert len(calls) == 1, f"paid fallback ran after mid-flight cancel: {calls}"
        assert calls[0][0].endswith(treg.FREE_SUFFIX)
        assert calls[0][1] is cancel

    def test_treg_free_429_retry_wait_wakes_immediately_on_cancel(self, monkeypatch):
        monkeypatch.setattr(treg, "FREE_ROUTES", frozenset({treg.LINKEDIN_SEARCH, treg.POSTS}))
        cancel = threading.Event()
        entered_wait = threading.Event()
        calls: list[str] = []

        def fake_request(method, url, **kwargs):
            calls.append(url)
            entered_wait.set()
            raise http.HTTPError(
                "rate limited",
                status_code=429,
                headers={"X-Treg-Error-Code": "sponsored_rate_limit", "Retry-After": "4"},
            )

        monkeypatch.setattr(http, "request", fake_request)
        client = treg.TregClient("dummy-treg-key")
        result_box: list[dict[str, Any]] = []
        done = threading.Event()

        def worker() -> None:
            result_box.append(
                client.linkedin_search(
                    "acme",
                    "past-month",
                    deadline_monotonic=time.monotonic() + 20.0,
                    cancel=cancel,
                )
            )
            done.set()

        start = time.monotonic()
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        assert entered_wait.wait(timeout=1.5)
        time.sleep(0.05)
        cancel.set()
        assert done.wait(timeout=1.5), "treg retry wait ignored cancel event"
        elapsed = time.monotonic() - start

        assert elapsed < 1.0, f"treg retry wait slept full Retry-After ({elapsed:.2f}s)"
        assert len(calls) == 1, f"treg retried or fell back to paid after cancel: {calls}"
        assert calls[0].endswith(treg.FREE_SUFFIX)
        assert result_box[0]["status"] == treg.TIMEOUT

    def test_trustpilot_ensure_session_ready_honors_deadline_while_warmup_lock_held(self, monkeypatch):
        monkeypatch.setattr(trustpilot, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_harvest_allowed", lambda _cfg: True)
        cli_mock = mock.Mock(side_effect=AssertionError("_run_cli should not run after lock timeout"))
        monkeypatch.setattr(trustpilot, "_run_cli", cli_mock)

        lock_acquired = threading.Event()
        release_lock = threading.Event()

        def holder() -> None:
            with trustpilot._warmup_lock:
                lock_acquired.set()
                release_lock.wait(timeout=5.0)

        t = threading.Thread(target=holder, daemon=True)
        t.start()
        assert lock_acquired.wait(timeout=1.5)
        try:
            start = time.monotonic()
            ready = trustpilot.ensure_session_ready(
                "Stripe", deadline=time.monotonic() + 0.12
            )
            elapsed = time.monotonic() - start
        finally:
            release_lock.set()
            t.join(timeout=2.0)

        assert ready is False
        assert elapsed < 0.8, f"ensure_session_ready waited past deadline ({elapsed:.2f}s)"
        cli_mock.assert_not_called()

    def test_trustpilot_search_honors_cancel_while_warmup_lock_held(self, monkeypatch):
        monkeypatch.setattr(trustpilot, "_is_available", lambda: True)
        monkeypatch.setattr(trustpilot, "_harvest_allowed", lambda _cfg: True)
        cli_mock = mock.Mock(side_effect=AssertionError("_run_cli should not run when cancelled"))
        monkeypatch.setattr(trustpilot, "_run_cli", cli_mock)

        lock_acquired = threading.Event()
        release_lock = threading.Event()
        cancel = threading.Event()

        def holder() -> None:
            with trustpilot._warmup_lock:
                lock_acquired.set()
                release_lock.wait(timeout=5.0)

        t = threading.Thread(target=holder, daemon=True)
        t.start()
        assert lock_acquired.wait(timeout=1.5)

        timer = threading.Timer(0.06, cancel.set)
        timer.daemon = True
        timer.start()
        try:
            start = time.monotonic()
            res = trustpilot.search_trustpilot(
                "Stripe",
                "2026-06-01",
                "2026-07-01",
                deadline=time.monotonic() + 10.0,
                cancel=cancel,
            )
            elapsed = time.monotonic() - start
        finally:
            timer.cancel()
            release_lock.set()
            t.join(timeout=2.0)

        assert elapsed < 0.8, f"search_trustpilot ignored cancel on _warmup_lock ({elapsed:.2f}s)"
        assert res["results"] == []
        assert "error" in res
        assert "needs_session" not in res
        cli_mock.assert_not_called()

    def test_adapters_survive_non_finite_and_overflow_json_counters(self, monkeypatch):
        # JSON 1e309 decodes to float('inf'); -1e309 decodes to float('-inf').
        ig_payload = json.loads(
            '{"reels": ['
            '{"code": "inf1", "play_count": 1e309, "like_count": -1e309, "comment_count": 5},'
            '{"code": "ok1", "play_count": 42, "like_count": 7, "comment_count": 2}'
            ']}'
        )
        ig_items = instagram._parse_items(ig_payload["reels"], "ai")
        assert len(ig_items) == 2
        assert ig_items[0]["engagement"]["views"] is None
        assert ig_items[0]["engagement"]["likes"] is None
        assert ig_items[0]["engagement"]["comments"] == 5
        assert ig_items[1]["engagement"]["views"] == 42

        tt_items = tiktok._parse_items(
            [
                {
                    "aweme_id": "1",
                    "desc": "inf reel",
                    "statistics": {
                        "play_count": float("inf"),
                        "digg_count": float("-inf"),
                        "comment_count": float("nan"),
                        "share_count": 3,
                    },
                },
                {
                    "aweme_id": "2",
                    "desc": "good reel",
                    "statistics": {"play_count": 99, "digg_count": 10},
                },
            ],
            "ai",
        )
        assert len(tt_items) == 2
        assert tt_items[0]["engagement"]["views"] is None
        assert tt_items[0]["engagement"]["likes"] is None
        assert tt_items[0]["engagement"]["comments"] is None
        assert tt_items[0]["engagement"]["shares"] == 3
        assert tt_items[1]["engagement"]["views"] == 99

        pin_items = pinterest._parse_items(
            [
                {
                    "id": "p1",
                    "title": "pin inf",
                    "save_count": float("inf"),
                    "comment_count": float("nan"),
                },
                {"id": "p2", "title": "pin ok", "save_count": 15, "comment_count": 4},
            ],
            "ai",
        )
        assert len(pin_items) == 2
        assert pin_items[0]["engagement"] == {"saves": 0, "comments": 0}
        assert pin_items[1]["engagement"] == {"saves": 15, "comments": 4}

        assert hackernews._safe_int(float("inf")) == 0
        assert hackernews._safe_int(float("-inf")) == 0
        assert hackernews._safe_int(float("nan")) == 0
        assert hackernews._safe_int(12) == 12

        ts_items = truthsocial.parse_truthsocial_response(
            {
                "statuses": [
                    {
                        "id": "s1",
                        "content": "<p>hello</p>",
                        "created_at": "2026-06-15T12:00:00Z",
                        "account": {"username": "alice"},
                        "favourites_count": float("inf"),
                        "reblogs_count": float("-inf"),
                        "replies_count": float("nan"),
                    }
                ]
            }
        )
        assert len(ts_items) == 1
        assert ts_items[0]["engagement"] == {"likes": 0, "reposts": 0, "replies": 0}

        monkeypatch.setattr(youtube_yt, "is_ytdlp_installed", lambda: False)
        monkeypatch.setattr(youtube_yt, "_fetch_transcript_direct", lambda *a, **kw: "")
        monkeypatch.setattr(
            http,
            "get",
            lambda *a, **kw: {
                "videos": [
                    {
                        "id": "dQw4w9WgXcQ",
                        "title": "video inf",
                        "views": float("inf"),
                        "likes": float("-inf"),
                        "comments": float("nan"),
                        "publishedTime": "2026-06-15T12:00:00Z",
                    }
                ]
            },
        )
        yt_res = youtube_yt.search_youtube_sc("ai", "2026-06-01", "2026-07-01", depth="quick", token="dummy-sc")
        assert len(yt_res["items"]) == 1
        assert yt_res["items"][0]["engagement"] == {"views": 0, "likes": 0, "comments": 0}

        bird_items = bird_x.parse_bird_response(
            {
                "tweets": [
                    {
                        "id": "1001",
                        "text": "hello world",
                        "createdAt": "2026-06-15T12:00:00Z",
                        "author": {"username": "bob"},
                        "likeCount": float("inf"),
                        "retweetCount": float("-inf"),
                        "replyCount": float("nan"),
                        "quoteCount": True,
                    },
                    {
                        "id": "1002",
                        "text": "partial valid",
                        "createdAt": "2026-06-15T12:00:00Z",
                        "author": {"username": "bob"},
                        "likeCount": float("inf"),
                        "retweetCount": 7,
                        "replyCount": float("nan"),
                        "quoteCount": False,
                    },
                ]
            }
        )
        assert len(bird_items) == 2
        assert bird_items[0]["engagement"] is None
        assert bird_items[1]["engagement"] == {
            "likes": None,
            "reposts": 7,
            "replies": None,
            "quotes": None,
        }
