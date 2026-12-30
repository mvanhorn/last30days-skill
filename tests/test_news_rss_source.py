"""Tests for the News RSS source adapter (lib/news_rss.py) and its default-on wiring."""

from __future__ import annotations

import datetime
import json
import subprocess
import types

import pytest

from lib import doctor, health, news_rss, normalize, pipeline, planner, render, schema, signals, subproc, ui


def _ok_proc(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["news-rss-pp-cli"], returncode=rc, stdout=stdout, stderr=stderr)


def test_build_search_args_has_separator_and_sanitizes_sources():
    cmd = news_rss._build_search_args(
        "-dash-query",
        days=14,
        limit=12,
        sources_csv="Google, invalid, local, google",
        db_path="/tmp/custom-news.db",
    )
    assert cmd[:6] == ["news-rss-pp-cli", "news", "--json", "--days", "14", "--limit"]
    assert cmd[6] == "12"
    assert "--sources" in cmd
    assert cmd[cmd.index("--sources") + 1] == "Google, invalid, local, google"
    assert cmd[cmd.index("--db") + 1] == "/tmp/custom-news.db"
    assert cmd[-2:] == ["--", "-dash-query"]
    assert news_rss._sanitize_sources_csv("Google, invalid, local, google") == "google,local"


def test_child_env_strips_secrets_and_node_options(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    monkeypatch.setenv("SCRAPECREATORS_API_KEY", "sc-secret-value")
    monkeypatch.setenv("NODE_OPTIONS", "--require /tmp/evil.js")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.internal:8080")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/cert.pem")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    env = news_rss._child_env()
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HTTPS_PROXY"] == "http://proxy.internal:8080"
    assert env["NO_PROXY"] == "localhost,127.0.0.1"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/cert.pem"
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert "OPENAI_API_KEY" not in env
    assert "SCRAPECREATORS_API_KEY" not in env
    assert "NODE_OPTIONS" not in env


def test_search_news_rss_overfetches_buffer_and_trims_to_depth_limit(monkeypatch):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: "/usr/local/bin/news-rss-pp-cli")
    captured_cmds: list[list[str]] = []

    post_cutoff = [
        {
            "id": f"after-{i}",
            "clean_title": f"Anthropic future article number {i}",
            "url": f"https://reuters.com/after-{i}",
            "published_date": "2026-12-10",
        }
        for i in range(6)
    ]
    in_window = [
        {
            "id": f"in-{i}",
            "clean_title": f"Anthropic in-window article number {i}",
            "url": f"https://reuters.com/in-{i}",
            "published_date": "2026-11-20",
        }
        for i in range(6)
    ]

    def fake_run(cmd, timeout, env=None):
        captured_cmds.append(list(cmd))
        return _ok_proc(stdout=json.dumps({"items": post_cutoff + in_window}))

    monkeypatch.setattr(news_rss.subproc, "run_with_timeout", fake_run)

    # depth="quick" has limit=4 -> requests min(40, 4 + 8) = 12 and trims back to 4.
    res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01", depth="quick")
    assert captured_cmds[0][captured_cmds[0].index("--limit") + 1] == "12"
    assert [r["id"] for r in res["results"]] == ["in-0", "in-1", "in-2", "in-3"]

    # Over-fetch buffer caps at 40 even for large depth limits.
    monkeypatch.setitem(news_rss.DEPTH_CONFIG, "deep", 38)
    news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01", depth="deep")
    assert captured_cmds[1][captured_cmds[1].index("--limit") + 1] == "40"


def test_search_news_rss_missing_binary(monkeypatch):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: None)
    res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    assert res["results"] == []
    assert "not on PATH" in res["error"]


def test_search_news_rss_windows_dates_and_caps_depth(monkeypatch):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: "/usr/local/bin/news-rss-pp-cli")
    payload = {
        "query": "Anthropic",
        "days": 30,
        "sources_used": ["bing", "google"],
        "items": [
            {
                "id": "old-1",
                "clean_title": "Anthropic old story outside window",
                "url": "https://reuters.com/old",
                "publisher": "Reuters",
                "publisher_domain": "reuters.com",
                "published_date": "2026-10-15",
                "source": "google-news",
            },
            {
                "id": "in-1",
                "clean_title": "Anthropic launches new Claude reasoning models",
                "url": "https://news.google.com/rss/articles/CBMi1",
                "canonical_url": "https://www.reuters.com/tech/anthropic-claude-models",
                "publisher": "Reuters",
                "publisher_domain": "reuters.com",
                "published_date": "2026-11-28",
                "summary": "Anthropic unveiled new enterprise reasoning capabilities.",
                "cluster_count": 3,
                "cluster_outlets": [
                    {"publisher": "Reuters"},
                    {"publisher": "Bloomberg"},
                    {"publisher": "Financial Times"},
                ],
                "source": "google-news+bing-news",
            },
            {
                "id": "future-1",
                "clean_title": "Anthropic story after to_date",
                "url": "https://reuters.com/future",
                "publisher": "Reuters",
                "publisher_domain": "reuters.com",
                "published_date": "2026-12-10",
                "source": "bing-news",
            },
            {
                "id": "undated-1",
                "clean_title": "Anthropic analysis with missing feed date",
                "url": "https://stratechery.com/anthropic-analysis",
                "publisher": "Stratechery",
                "publisher_domain": "stratechery.com",
                "published_date": "",
                "source": "rss-pack",
            },
        ],
    }
    captured_cmd: list[str] = []

    def fake_run(cmd, timeout, env=None):
        captured_cmd.extend(cmd)
        return _ok_proc(stdout=json.dumps(payload))

    monkeypatch.setattr(news_rss.subproc, "run_with_timeout", fake_run)
    res = news_rss.search_news_rss(
        "Anthropic",
        "2026-11-01",
        "2026-12-01",
        depth="quick",
        config={"LAST30DAYS_NEWS_RSS_SOURCES": "google,bing,bad", "LAST30DAYS_NEWS_RSS_DB": "/tmp/n.db"},
    )
    assert "--sources" in captured_cmd
    assert captured_cmd[captured_cmd.index("--sources") + 1] == "google,bing"
    assert captured_cmd[captured_cmd.index("--db") + 1] == "/tmp/n.db"
    assert [r["id"] for r in res["results"]] == ["in-1", "undated-1"]

    parsed = news_rss.parse_news_rss_response(res, query="Anthropic")
    assert len(parsed) == 2
    first = parsed[0]
    assert first["url"] == "https://www.reuters.com/tech/anthropic-claude-models"
    assert first["publisher"] == "Reuters"
    assert first["cluster_count"] == 3
    assert first["cluster_outlets"] == ["Reuters", "Bloomberg", "Financial Times"]
    assert first["date"] == "2026-11-28"

    norm = normalize.normalize_source_items("news_rss", parsed, "2026-11-01", "2026-12-01")
    assert len(norm) == 2
    assert norm[0].source == "news_rss"
    assert norm[0].container == "Reuters"
    assert norm[0].date_confidence == "high"
    assert norm[0].metadata["cluster_count"] == 3
    assert norm[1].date_confidence == "low"


def test_news_rss_record_timestamps_are_normalized_to_utc_days():
    assert news_rss._record_iso_date({"published_at": "2026-06-15T23:30:00-07:00"}) == "2026-06-16"
    assert news_rss._record_iso_date({"published_at": "2026-06-16T00:30:00+09:00"}) == "2026-06-15"
    assert news_rss._record_iso_date({"published_at": "2026-06-15T12:00:00Z"}) == "2026-06-15"
    assert news_rss._record_iso_date({"published_at": "Wed, 15 Jun 2026 23:30:00 -0700"}) == "2026-06-16"
    assert news_rss._record_iso_date({"published_at": "2026-06-15T12:00:00"}) == "2026-06-15"
    # Keep the date-prefix fallback for an unrecognized trailing suffix.
    assert news_rss._record_iso_date({"published_at": "2026-06-15T25:99:99"}) == "2026-06-15"


def test_search_news_rss_windows_offset_timestamps_in_utc(monkeypatch):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: "/usr/local/bin/news-rss-pp-cli")
    payload = {
        "items": [
            {
                "id": "in-start",
                "clean_title": "Anthropic starts the day in UTC",
                "url": "https://reuters.com/in-start",
                "published_at": "2026-10-31T23:30:00-07:00",
            },
            {
                "id": "out-after",
                "clean_title": "Anthropic story after the UTC window closes",
                "url": "https://reuters.com/out-after",
                "published_at": "2026-12-01T23:30:00-07:00",
            },
            {
                "id": "in-date",
                "clean_title": "Anthropic dated article mid window",
                "url": "https://reuters.com/in-date",
                "published_date": "2026-11-15",
            },
        ],
    }
    monkeypatch.setattr(
        news_rss.subproc, "run_with_timeout",
        lambda *_a, **_k: _ok_proc(stdout=json.dumps(payload)),
    )

    res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01", depth="quick")

    assert [r["id"] for r in res["results"]] == ["in-start", "in-date"]


@pytest.mark.parametrize(
    "invalid_timestamp",
    ["0001-01-01T00:30:00+01:00", "9999-12-31T23:30:00-01:00"],
)
def test_search_news_rss_keeps_valid_stories_when_a_timestamp_overflows_utc(
    monkeypatch, invalid_timestamp,
):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: "/usr/local/bin/news-rss-pp-cli")
    payload = {
        "items": [
            {
                "id": "fallback-date",
                "clean_title": "Anthropic archive story with invalid timestamp",
                "url": "https://example.com/fallback-date",
                "published_at": invalid_timestamp,
                "date": "2026-11-03",
            },
            {
                "id": "in-start",
                "clean_title": "Anthropic starts the day in UTC",
                "url": "https://example.com/in-start",
                "published_at": "2026-10-31T23:30:00-07:00",
            },
        ],
    }
    monkeypatch.setattr(
        news_rss.subproc, "run_with_timeout",
        lambda *_a, **_k: _ok_proc(stdout=json.dumps(payload)),
    )

    response = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    records = news_rss.parse_news_rss_response(response, query="Anthropic")

    assert [(record["id"], record["date"]) for record in records] == [
        ("fallback-date", "2026-11-03"),
        ("in-start", "2026-11-01"),
    ]


def test_window_days_uses_utc_today_when_local_day_is_behind(monkeypatch):
    class LocalDate(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 1)

    class UtcDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            utc = datetime.datetime(2026, 12, 2, 2, 0, tzinfo=datetime.timezone.utc)
            return utc.astimezone(tz) if tz is not None else utc.replace(tzinfo=None)

    monkeypatch.setattr(
        news_rss, "datetime",
        types.SimpleNamespace(date=LocalDate, datetime=UtcDateTime, timezone=datetime.timezone),
    )

    assert news_rss._window_days("2026-11-01", "2026-12-01") == 32


def test_search_news_rss_distinguishes_malformed_json_and_errors(monkeypatch):
    monkeypatch.setattr(news_rss.shutil, "which", lambda _name: "/usr/local/bin/news-rss-pp-cli")

    # Non-zero exit with URL userinfo scrubbed.
    monkeypatch.setattr(
        news_rss.subproc,
        "run_with_timeout",
        lambda *_a, **_k: _ok_proc(rc=1, stderr="proxy error https://user:pass@proxy.example:8080/"),
    )
    err_res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    assert err_res["results"] == []
    assert "user:pass@" not in err_res["error"]

    # Timeout handled cleanly.
    def raise_timeout(*_a, **_k):
        raise subproc.SubprocTimeout("news-rss-pp-cli timed out after 30s")

    monkeypatch.setattr(news_rss.subproc, "run_with_timeout", raise_timeout)
    to_res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    assert to_res["results"] == []
    assert "timed out" in to_res["error"]

    # Unexpected JSON shape returns error rather than silent empty.
    monkeypatch.setattr(
        news_rss.subproc,
        "run_with_timeout",
        lambda *_a, **_k: _ok_proc(stdout='{"unexpected": 123}'),
    )
    shape_res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    assert shape_res["results"] == []
    assert "unexpected News RSS response shape" in shape_res["error"]

    # Valid empty SearchResult (items: null or []) is empty without error.
    monkeypatch.setattr(
        news_rss.subproc,
        "run_with_timeout",
        lambda *_a, **_k: _ok_proc(stdout='{"query": "Anthropic", "days": 30, "items": []}'),
    )
    empty_res = news_rss.search_news_rss("Anthropic", "2026-11-01", "2026-12-01")
    assert empty_res["results"] == []
    assert "error" not in empty_res


def test_parse_news_rss_drops_short_headlines_off_topic_and_dupes():
    raw = {
        "results": [
            {
                "id": "1",
                "clean_title": "Reuters",  # too short (< 3 words)
                "url": "https://reuters.com",
                "publisher": "Reuters",
            },
            {
                "id": "2",
                "clean_title": "Completely unrelated weather forecast for Antarctica tomorrow",
                "url": "https://weather.example/antarctica",
                "publisher": "Weather",
            },
            {
                "id": "3",
                "clean_title": "Anthropic expands Claude access for global teams",
                "canonical_url": "https://bloomberg.com/anthropic-claude/",
                "publisher": "Bloomberg",
                "published_date": "2026-12-01",
            },
            {
                "id": "4",
                "clean_title": "Anthropic expands Claude access for global teams duplicate",
                "canonical_url": "https://bloomberg.com/anthropic-claude",
                "publisher": "Bloomberg",
                "published_date": "2026-12-01",
            },
        ]
    }
    parsed = news_rss.parse_news_rss_response(raw, query="Anthropic Claude")
    assert len(parsed) == 1
    assert parsed[0]["id"] == "3"


def test_parse_news_rss_preserves_case_sensitive_article_urls():
    urls = [
        "https://NEWS.example/articles/AbC?id=X",
        "https://news.example/articles/abc?id=X",
        "https://news.example/articles/AbC?id=x",
        "https://news.example/articles/AbC/?id=X",
    ]
    raw = {
        "results": [
            {"id": str(index), "title": "Anthropic expands Claude access", "url": url}
            for index, url in enumerate(urls)
        ]
    }

    parsed = news_rss.parse_news_rss_response(raw, query="Anthropic Claude")

    assert [item["url"] for item in parsed] == urls[:3]


def test_parse_news_rss_keeps_relevant_copy_after_off_topic_tracking_link():
    raw = {
        "results": [
            {
                "id": "off-topic",
                "title": "Industry group publishes its latest report",
                "url": "https://news.example/report?utm_source=rss",
            },
            {
                "id": "relevant",
                "title": "Industry group publishes its latest report",
                "summary": "The report covers Anthropic Claude adoption.",
                "url": "https://news.example/report",
            },
            {
                "id": "duplicate",
                "title": "Industry group publishes its latest report",
                "summary": "The report covers Anthropic Claude adoption.",
                "url": "https://news.example/report?utm_source=site",
            },
        ]
    }

    parsed = news_rss.parse_news_rss_response(raw, query="Anthropic Claude")

    assert [item["id"] for item in parsed] == ["relevant"]


def test_news_rss_wired_across_pipeline_planner_signals_render_ui_and_doctor(monkeypatch):
    assert "news_rss" in pipeline.MOCK_AVAILABLE_SOURCES
    assert "news_rss" in planner.HOST_PLAN_BACKFILL_SOURCES
    assert "news_rss" in planner.SOURCE_CAPABILITIES
    assert signals.source_quality("news_rss") == pytest.approx(0.55)
    assert news_rss.DEPTH_CONFIG == {"quick": 4, "default": 8, "deep": 15}
    assert "news_rss" in signals._NO_ENGAGEMENT_SCORE_SOURCES
    assert render.SOURCE_LABELS["news_rss"] == "News RSS"
    assert "news_rss" in ui.SOURCE_COMPLETION_META
    assert doctor.CLI_DEPENDENCIES["news_rss"] == "news-rss-pp-cli"

    # available_sources includes news_rss when news-rss-pp-cli is on PATH.
    monkeypatch.setattr(
        pipeline,
        "which",
        lambda name: "/usr/local/bin/news-rss-pp-cli" if name == "news-rss-pp-cli" else None,
    )
    avail = pipeline.available_sources({})
    assert "news_rss" in avail

    # EXCLUDE_SOURCES=news_rss disables it cleanly.
    avail_excluded = pipeline.available_sources({"EXCLUDE_SOURCES": "news_rss"})
    assert "news_rss" not in avail_excluded

    # Doctor reports news_rss cleanly via _news_rss_record.
    monkeypatch.setattr(
        health,
        "probe_dependency",
        lambda name: health.DependencyProbe(
            name=name,
            status=health.OK if name == "news-rss-pp-cli" else health.MISSING,
            detail="news-rss-pp-cli 2026.12.1" if name == "news-rss-pp-cli" else "not found",
        ),
    )
    rec = doctor._news_rss_record({})
    assert rec["status"] == health.OK


def test_parse_news_rss_keeps_cjk_headlines_without_spaces():
    raw = {
        "results": [
            {
                "id": "jp-1",
                "clean_title": "任天堂新作ゲーム発表まとめ",
                "url": "https://example.jp/nintendo-news",
                "publisher": "日経",
                "published_date": "2026-12-01",
                "source": "rss-pack",
            },
            {
                "id": "zh-1",
                "clean_title": "人工智能芯片发布最新突破",
                "url": "https://example.cn/ai-chip",
                "publisher": "科技日报",
                "published_date": "2026-12-01",
                "source": "google-news",
            },
        ]
    }
    parsed_jp = news_rss.parse_news_rss_response(raw, query="任天堂新作")
    assert [p["id"] for p in parsed_jp] == ["jp-1"]
    parsed_zh = news_rss.parse_news_rss_response(raw, query="人工智能芯片")
    assert [p["id"] for p in parsed_zh] == ["zh-1"]


def test_parse_news_rss_scores_content_only_newsletters():
    raw = {
        "results": [
            {
                "id": "nl-1",
                "clean_title": "Weekly Engineering Digest Issue 42",
                "summary": "",
                "content": "Deep dive into Anthropic Claude tool-use architecture and prompt caching benchmarks.",
                "canonical_url": "https://newsletter.example/issue-42",
                "publisher": "Weekly Engineering",
                "publisher_domain": "newsletter.example",
                "published_date": "2026-12-01",
                "source": "rss-pack",
            },
        ]
    }
    parsed = news_rss.parse_news_rss_response(raw, query="Anthropic Claude prompt caching")
    assert len(parsed) == 1
    assert parsed[0]["id"] == "nl-1"
    assert "prompt caching" in parsed[0]["summary"]


def test_pipeline_news_rss_surfaces_fetch_failures_for_partial_and_empty_runs(monkeypatch):
    sq = schema.SubQuery(
        label="primary",
        search_query="Anthropic",
        ranking_query="Anthropic",
        sources=["news_rss"],
    )

    # Case 1: partial failure with usable story -> PARTIAL outcome with detail.
    monkeypatch.setattr(
        news_rss,
        "search_news_rss",
        lambda *_a, **_k: {
            "results": [
                {
                    "id": "ok-1",
                    "clean_title": "Anthropic announces new enterprise safety report",
                    "url": "https://reuters.com/anthropic-report",
                    "publisher": "Reuters",
                    "published_date": "2026-12-01",
                    "source": "google-news",
                }
            ],
            "fetch_failures": [
                {"source": "bing", "error": "HTTP 503 upstream unavailable"},
            ],
        },
    )
    runtime = schema.ProviderRuntime(
        reasoning_provider="local",
        planner_model="",
        rerank_model="",
    )
    items_partial, art_partial = pipeline._retrieve_stream_impl(
        source="news_rss",
        subquery=sq,
        topic="Anthropic",
        raw_topic="Anthropic",
        date_range=("2026-11-01", "2026-12-02"),
        depth="default",
        config={},
        runtime=runtime,
        mock=False,
    )
    assert len(items_partial) == 1
    assert art_partial["_source_outcome"]["state"] == schema.PARTIAL
    assert "bing: HTTP 503" in art_partial["_source_outcome"]["detail"]

    # Case 2: fetch_failures with zero usable stories -> failure outcome, not clean empty.
    monkeypatch.setattr(
        news_rss,
        "search_news_rss",
        lambda *_a, **_k: {
            "results": [],
            "fetch_failures": [
                {"source": "google", "error": "HTTP 429 rate limited"},
                {"source": "bing", "error": "request timeout"},
            ],
        },
    )
    items_failed, art_failed = pipeline._retrieve_stream_impl(
        source="news_rss",
        subquery=sq,
        topic="Anthropic",
        raw_topic="Anthropic",
        date_range=("2026-11-01", "2026-12-02"),
        depth="default",
        config={},
        runtime=runtime,
        mock=False,
    )
    assert items_failed == []
    assert art_failed["_source_outcome"]["state"] != schema.NO_RESULTS
    assert "google: HTTP 429" in art_failed["_source_outcome"]["detail"]


def test_unwrap_bing_redirect_and_clean_publisher():
    bing = (
        "http://www.bing.com/news/apiclick.aspx?ref=FexRss&aid=&"
        "url=https%3A%2F%2Fwww.reuters.com%2Fmarkets%2Ffed-rates-2026&c=123"
    )
    assert news_rss._unwrap_bing_redirect(bing) == "https://www.reuters.com/markets/fed-rates-2026"
    # Non-http target scheme is never unwrapped.
    bad = "http://www.bing.com/news/apiclick.aspx?url=javascript%3Aalert(1)"
    assert news_rss._unwrap_bing_redirect(bad) == bad
    # Normal URLs pass through unchanged.
    direct = "https://www.wsj.com/economy/fed-rates"
    assert news_rss._unwrap_bing_redirect(direct) == direct

    assert news_rss._clean_publisher("ABC News - Breaking News, Latest News and Videos") == "ABC News"
    assert news_rss._clean_publisher("CNBC | Stock Market & Business News Today") == "CNBC"
    assert news_rss._clean_publisher("The Wall Street Journal") == "The Wall Street Journal"


def test_planner_gives_news_rss_supporting_weight_below_social():
    default_prod = planner._default_source_weights("product", ["reddit", "youtube", "news_rss"])
    assert default_prod["news_rss"] < default_prod["reddit"]
    assert default_prod["news_rss"] < default_prod["youtube"]

    default_news = planner._default_source_weights("breaking_news", ["reddit", "x", "news_rss"])
    assert default_news["news_rss"] < default_news["reddit"]
    assert default_news["news_rss"] < default_news["x"]

    # Backfilled news_rss sits below social when host omitted it from source_weights.
    backfilled = planner._sanitize_source_weights(
        {"reddit": 1.0, "x": 1.0},
        available={"reddit", "x", "news_rss"},
        requested=set(),
        eligible_sources=["reddit", "x", "news_rss"],
        topic="Claude Code",
        intent_hint="product",
        depth="default",
    )
    assert backfilled["news_rss"] < backfilled["reddit"]
    assert backfilled["news_rss"] < backfilled["x"]

    # Explicit host weight for news_rss is preserved relative to other sources.
    explicit = planner._sanitize_source_weights(
        {"reddit": 1.0, "news_rss": 2.0},
        available={"reddit", "news_rss"},
        requested=set(),
        eligible_sources=["reddit", "news_rss"],
        topic="Federal Reserve",
        intent_hint="breaking_news",
        depth="default",
    )
    assert explicit["news_rss"] > explicit["reddit"]
