"""Tests for the arXiv source adapter (lib/arxiv.py).

Covers query construction (quoted phrase + relevance sort), the recency
cutoff that doubles as off-topic gating, field mapping, and graceful
degradation when the binary is absent.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from lib import arxiv


NOW = datetime(2026, 6, 27, tzinfo=timezone.utc)
DATE_CLAUSE = "submittedDate:[202506270000 TO 202606280000]"


def _entry(title, published, summary="An abstract.", authors=("Ada Lovelace",), abs_url="https://arxiv.org/abs/2606.00001v1"):
    return {
        "id": "http://arxiv.org/abs/2606.00001v1",
        "title": title,
        "summary": summary,
        "published": published,
        "authors": [{"name": a} for a in authors],
        "categories": [{"term": "cs.AI"}],
        "links": [
            {"rel": "alternate", "href": abs_url, "type": "text/html"},
            {"rel": "related", "href": "https://arxiv.org/pdf/2606.00001v1", "title": "pdf"},
        ],
    }


# ---- query construction ----

def test_search_query_is_quoted_phrase_relevance_sorted():
    args = arxiv._build_search_args("AI coding agents", 10, DATE_CLAUSE)
    assert args[args.index("--search-query") + 1] == (
        f'all:"AI coding agents" AND {DATE_CLAUSE}'
    )
    assert args[args.index("--sort-by") + 1] == "relevance"


def test_search_query_strips_inner_quotes():
    q = arxiv._build_search_query('say "hello" world')
    assert q == 'all:"say hello world"'


def test_unquoted_fallback_search_args_conjoin_terms_at_command_boundary():
    args = arxiv._build_search_args("AI video generation advances", 10, DATE_CLAUSE, quoted=False)
    assert args == [
        "arxiv-pp-cli",
        "query",
        "--search-query",
        f'all:"AI" AND all:"video" AND all:"generation" AND all:"advances" AND {DATE_CLAUSE}',
        "--sort-by",
        "relevance",
        "--max-results",
        "10",
        "--agent",
    ]


def test_unquoted_fallback_quotes_operator_and_colon_terms_at_command_boundary():
    args = arxiv._build_search_args("AI AND OR title:video", 5, DATE_CLAUSE, quoted=False)
    assert args[args.index("--search-query") + 1] == (
        f'all:"AI" AND all:"AND" AND all:"OR" AND all:"title:video" AND {DATE_CLAUSE}'
    )


def test_current_window_covers_partial_recency_day_and_all_of_report_end(monkeypatch):
    now = NOW.replace(hour=13, minute=42, second=30)
    monkeypatch.setattr(arxiv, "_today", lambda: now)
    assert arxiv._submitted_date_clause("2026-06-27") == (
        "submittedDate:[202506261342 TO 202606280000]"
    )
    entries = [
        _entry("Before the exact cutoff", "2025-06-26T13:42:30Z"),
        _entry("Inside the recency window", "2025-06-26T13:42:31Z"),
        _entry("Later today", "2026-06-27T23:59:59Z"),
        _entry("Tomorrow", "2026-06-28T00:00:00Z"),
    ]
    items = arxiv.parse_arxiv_response({"results": entries}, to_date="2026-06-27")
    assert [item["title"] for item in items] == ["Inside the recency window", "Later today"]


def test_date_bounds_stay_within_supported_calendar(monkeypatch):
    monkeypatch.setattr(arxiv, "_today", lambda: NOW)
    assert arxiv._submitted_date_clause("0001-12-01") == (
        "submittedDate:[000101010000 TO 000112020000]"
    )
    assert arxiv._submitted_date_clause("9999-12-31") == (
        "submittedDate:[202506260000 TO 999912312359]"
    )


# ---- envelope extraction ----

def test_extract_entries_handles_nested_results_envelope():
    data = {"meta": {"source": "live"}, "results": {"entries": [{"title": "X"}]}}
    entries = arxiv._extract_entries(data)
    assert len(entries) == 1 and entries[0]["title"] == "X"


# ---- happy path + field mapping ----

def test_happy_path_maps_fields():
    recent = (NOW - timedelta(days=10)).strftime("%Y-%m-%dT12:00:00Z")
    resp = {"results": [_entry("Agent Memory as a Database", recent, authors=("A", "B"))]}
    items = arxiv.parse_arxiv_response(resp, query="agent memory", today=NOW)
    assert len(items) == 1
    it = items[0]
    assert it["title"] == "Agent Memory as a Database"
    assert it["url"] == "https://arxiv.org/abs/2606.00001v1"  # alternate, not pdf
    assert it["date"] == (NOW - timedelta(days=10)).date().isoformat()
    assert it["authors"] == ["A", "B"]
    assert it["author"] == "A et al."  # multi-author label


def test_url_prefers_alternate_over_pdf():
    recent = (NOW - timedelta(days=5)).strftime("%Y-%m-%dT12:00:00Z")
    resp = {"results": [_entry("T", recent)]}
    items = arxiv.parse_arxiv_response(resp, query="t", today=NOW)
    assert "/pdf/" not in items[0]["url"]
    assert "/abs/" in items[0]["url"]


# ---- recency cutoff (also off-topic gating) ----

def test_recency_cutoff_drops_stale_paper():
    stale = (NOW - timedelta(days=arxiv.RECENCY_DAYS + 30)).strftime("%Y-%m-%dT12:00:00Z")
    resp = {"results": [_entry("Old Paper", stale)]}
    items = arxiv.parse_arxiv_response(resp, query="old paper", today=NOW)
    assert items == []


def test_off_topic_control_drops_via_recency():
    # The "Golden State Warriors" keyword match is a 2017 stats paper -- the
    # recency cutoff is what keeps arXiv quiet on non-research topics.
    old = "2017-06-12T12:00:00Z"
    resp = {"results": [_entry("Do Steph Curry and Klay Thompson Have Hot Hands?", old)]}
    items = arxiv.parse_arxiv_response(resp, query="Golden State Warriors", today=NOW)
    assert items == []


def test_unparseable_or_missing_date_is_dropped():
    resp = {"results": [_entry("No Date", None), _entry("Bad Date", "not-a-date")]}
    items = arxiv.parse_arxiv_response(resp, query="x", today=NOW)
    assert items == []


def test_future_dated_entry_is_dropped():
    future = (NOW + timedelta(days=5)).strftime("%Y-%m-%dT12:00:00Z")
    resp = {"results": [_entry("Future", future)]}
    items = arxiv.parse_arxiv_response(resp, query="future", today=NOW)
    assert items == []


# ---- error / degradation paths ----

def test_binary_absent_returns_empty(monkeypatch):
    monkeypatch.setattr(arxiv.shutil, "which", lambda _bin: None)
    resp = arxiv.search_arxiv("anything", "2026-06-01", "2026-06-27")
    assert resp["results"] == []
    assert "error" in resp


def test_empty_topic_returns_empty():
    assert arxiv.search_arxiv("   ", "2026-06-01", "2026-06-27") == {"results": []}


def test_parse_handles_non_list_results():
    assert arxiv.parse_arxiv_response({"results": "oops"}, query="x", today=NOW) == []
    assert arxiv.parse_arxiv_response({}, query="x", today=NOW) == []


def test_quote_only_topic_returns_empty():
    # A topic of only quote characters cleans to an empty phrase; don't search.
    assert arxiv.search_arxiv('"', "2026-06-01", "2026-06-27") == {"results": []}


def test_same_day_future_timestamp_is_kept():
    # A paper announced later the same UTC day yields age_days == -1; the
    # one-day grace keeps it rather than dropping it as "future".
    later_today = NOW.replace(hour=23, minute=59).strftime("%Y-%m-%dT%H:%M:00Z")
    resp = {"results": [_entry("Fresh paper", later_today)]}
    items = arxiv.parse_arxiv_response(resp, query="fresh paper", today=NOW.replace(hour=1))
    assert len(items) == 1


def test_as_of_uses_the_utc_publication_day_for_offset_timestamps():
    entries = [
        _entry("End day", "2026-06-27T23:30:00Z"),
        _entry("Same instant", "2026-06-28T07:30:00+08:00"),
        _entry("Next day", "2026-06-27T20:00:00-04:00"),
    ]
    items = arxiv.parse_arxiv_response(
        {"results": entries}, today=NOW + timedelta(days=1), to_date="2026-06-27"
    )

    assert [(item["title"], item["date"]) for item in items] == [
        ("End day", "2026-06-27"),
        ("Same instant", "2026-06-27"),
    ]


def test_as_of_window_anchors_recency_and_drops_later_papers(monkeypatch):
    # An --as-of run ends the window in the past. The adapter must judge
    # recency from that end date, not from the real clock: a paper published
    # after the window cannot appear, and one from just inside it must not be
    # dropped as "older than a year" relative to today.
    from lib import pipeline, schema

    entries = [
        _entry("Window paper", "2025-05-20T12:00:00Z"),
        _entry("End day paper", "2025-06-01T23:30:00Z"),
        _entry("Later paper", "2025-06-02T00:30:00Z"),
        _entry("Much later paper", "2026-01-15T12:00:00Z"),
    ]
    monkeypatch.setattr(
        arxiv, "search_arxiv", lambda *_args, **_kwargs: {"results": entries}
    )
    subquery = schema.SubQuery(
        label="primary",
        search_query="paper",
        ranking_query="paper",
        sources=["arxiv"],
    )

    items, _ = pipeline._retrieve_stream_impl(
        topic="paper",
        subquery=subquery,
        source="arxiv",
        config={},
        depth="quick",
        date_range=("2025-05-02", "2025-06-01"),
        runtime=schema.ProviderRuntime(
            reasoning_provider="none",
            planner_model="none",
            rerank_model="none",
        ),
        mock=False,
    )

    assert [item["title"] for item in items] == ["Window paper", "End day paper"]


def test_as_of_excludes_revisions_after_the_utc_end_date(monkeypatch):
    from lib import pipeline, schema

    published = "2025-05-20T12:00:00Z"
    first = dict(_entry("Original", published, summary="Original abstract."), updated=published)
    revised = dict(
        _entry(
            "Revised",
            published,
            summary="Changed abstract.",
            abs_url="https://arxiv.org/abs/2606.00001v2",
        ),
        id="http://arxiv.org/abs/2606.00001v2",
        updated="2025-06-02T00:00:00Z",
    )
    entries = [
        first,
        revised,
        dict(_entry("End day", published), updated="2025-06-01T23:59:59Z"),
        _entry("Missing update", published),
        dict(_entry("Invalid update", published), updated="not a date"),
    ]
    monkeypatch.setattr(
        arxiv, "search_arxiv", lambda *_args, **_kwargs: {"results": entries}
    )
    items, _ = pipeline._retrieve_stream_impl(
        topic="paper",
        subquery=schema.SubQuery(
            label="primary", search_query="paper", ranking_query="paper", sources=["arxiv"]
        ),
        source="arxiv",
        config={},
        depth="quick",
        date_range=("2025-05-02", "2025-06-01"),
        runtime=schema.ProviderRuntime(
            reasoning_provider="none", planner_model="none", rerank_model="none"
        ),
        mock=False,
    )

    assert [item["title"] for item in items] == [
        "Original", "End day", "Missing update", "Invalid update"
    ]
    assert items[0]["summary"] == "Original abstract."

    latest = arxiv.parse_arxiv_response(
        {"results": [revised]},
        today=datetime(2025, 6, 2, tzinfo=timezone.utc),
        to_date="2025-06-02",
    )
    assert [(item["summary"], item["date"]) for item in latest] == [
        ("Changed abstract.", "2025-05-20")
    ]


def test_arxiv_retrieval_filters_before_relevance_limit(monkeypatch):
    from lib import pipeline, schema

    topic = "graph neural networks"
    current_entries = [
        _entry(f"Graph neural networks paper {i}", published)
        for i, published in enumerate([
            "2025-11-25T00:00:00Z",
            "2026-04-11T12:00:00Z",
            "2026-10-05T12:00:00Z",
            "2026-11-10T12:00:00Z",
            "2026-11-25T23:59:59Z",
        ])
    ]
    ranked_entries = [
        _entry(f"Stale graph neural networks paper {i}", "2025-11-24T23:59:59Z")
        for i in range(5)
    ] + [_entry("Later graph neural networks paper", "2026-11-26T00:00:01Z")] + current_entries
    monkeypatch.setattr(arxiv, "_today", lambda: datetime(2026, 11, 26, tzinfo=timezone.utc))
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)

    def fake_run(cmd, timeout):
        query = cmd[cmd.index("--search-query") + 1]
        limit = int(cmd[cmd.index("--max-results") + 1])
        assert cmd[cmd.index("--sort-by") + 1] == "relevance"
        assert limit == 5
        entries = ranked_entries
        _, _, submitted_range = query.partition(" AND submittedDate:[")
        if submitted_range:
            start, end = submitted_range.removesuffix("]").split(" TO ")
            lower = datetime.strptime(start, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            upper = datetime.strptime(end, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
            entries = [
                entry for entry in entries
                if lower <= datetime.fromisoformat(entry["published"]) <= upper
            ]
        return _Proc(0, json.dumps({"results": {"entries": entries[:limit]}}))

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    items, _ = pipeline._retrieve_stream_impl(
        topic=topic,
        subquery=schema.SubQuery(
            label="primary", search_query=topic, ranking_query=topic, sources=["arxiv"],
        ),
        source="arxiv",
        config={},
        depth="quick",
        date_range=("2026-10-26", "2026-11-25"),
        runtime=schema.ProviderRuntime(
            reasoning_provider="none", planner_model="none", rerank_model="none",
        ),
        mock=False,
    )
    assert [item["title"] for item in items] == [entry["title"] for entry in current_entries]


class _Proc:
    def __init__(self, rc, out, err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_run_cli_flattens_nested_envelope(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    payload = '{"meta":{},"results":{"entries":[{"title":"X"}]}}'
    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", lambda cmd, timeout: _Proc(0, payload))
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp["results"] == [{"title": "X"}]


def test_run_cli_nonzero_exit_returns_error(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", lambda cmd, timeout: _Proc(1, "", "boom\nmore"))
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp["results"] == [] and "boom" in resp["error"]


def test_run_cli_bad_json_returns_error(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", lambda cmd, timeout: _Proc(0, "not json"))
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp["results"] == [] and "error" in resp


def test_empty_stdout_returns_error_without_retry(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return _Proc(0, "")

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp == {"results": [], "error": "empty stdout"}
    assert len(calls) == 1


def test_unrecognized_json_returns_error_without_retry(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return _Proc(0, '{"status":"ok"}')

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp == {"results": [], "error": "unrecognized JSON response"}
    assert len(calls) == 1


def test_recognized_empty_list_retries(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return _Proc(0, "[]")

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp == {"results": []}
    assert len(calls) == 2


# ---- unquoted-retry on zero results (#908) ----

def test_zero_result_quoted_query_retries_unquoted_and_finds_results(monkeypatch):
    """A natural-language multi-word topic matches nothing as an exact
    phrase, but the unquoted retry finds it -- the fix for #908."""
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    monkeypatch.setattr(arxiv, "_today", lambda: NOW + timedelta(days=1))
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        query = cmd[cmd.index("--search-query") + 1]
        if query == f'all:"AI video generation advances" AND {DATE_CLAUSE}':
            return _Proc(0, '{"results":{"entries":[]}}')
        return _Proc(0, '{"results":{"entries":[{"title":"AI video generation advances"}]}}')

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("AI video generation advances", "2026-06-01", "2026-06-27")
    assert resp["results"] == [{"title": "AI video generation advances"}]
    assert len(calls) == 2
    assert f'all:"AI video generation advances" AND {DATE_CLAUSE}' in calls[0]
    assert f'all:"AI" AND all:"video" AND all:"generation" AND all:"advances" AND {DATE_CLAUSE}' in calls[1]


def test_zero_result_quoted_query_retry_also_empty_returns_empty(monkeypatch):
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return _Proc(0, '{"results":{"entries":[]}}')

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("truly obscure nonsense topic", "2026-06-01", "2026-06-27")
    assert resp["results"] == []
    assert "error" not in resp
    assert len(calls) == 2


def test_real_cli_error_does_not_trigger_unquoted_retry(monkeypatch):
    """A genuine failure (nonzero exit) must not retry -- only a clean
    zero-result success should (R6)."""
    monkeypatch.setattr(arxiv, "_is_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return _Proc(1, "", "boom")

    monkeypatch.setattr(arxiv.subproc, "run_with_timeout", fake_run)
    resp = arxiv.search_arxiv("topic", "2026-06-01", "2026-06-27")
    assert resp["results"] == [] and "boom" in resp["error"]
    assert len(calls) == 1
