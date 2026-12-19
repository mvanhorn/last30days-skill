"""Historical-window regressions through GitHub search and normalization."""

from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import pytest

from lib import github, pipeline, schema


@pytest.mark.parametrize("depth, count", [("quick", 15), ("default", 30), ("deep", 60)])
@pytest.mark.parametrize("token", [None, "test-token"])
def test_search_preserves_both_window_bounds_in_every_query(depth, count, token):
    with patch.object(github, "_resolve_token", return_value=token), patch.object(
        github, "_fetch_json", return_value={"items": []}, autospec=True
    ) as fetch:
        github.search_github(
            "react created:>2025-01-01", "2024-02-01", "2024-02-29", depth=depth
        )

    expected_qualifiers = ["is:issue", "is:pull-request"] if token else [None]
    assert fetch.call_count == len(expected_qualifiers)
    for call, qualifier in zip(fetch.call_args_list, expected_qualifiers):
        params = parse_qs(urlparse(call.args[0]).query)
        expected_query = "is:public react created:2024-02-01..2024-02-29 in:title"
        if qualifier:
            expected_query += f" {qualifier}"
        assert params["q"] == [expected_query]
        expected_count = count if token else 10
        assert params["per_page"] == [str(expected_count)]
        assert params["sort"] == ["reactions"]
        assert params["order"] == ["desc"]
        assert call.kwargs["token"] == token


@pytest.mark.parametrize("token", [None, "test-token"])
def test_search_and_parse_include_full_boundary_days_and_exclude_adjacent_days(token):
    timestamps = [
        "2024-01-31T23:59:59Z",
        "2024-02-01T00:00:00Z",
        "2024-02-29T23:59:59Z",
        "2024-03-01T00:00:00Z",
    ]
    raw_items = [
        {
            "id": index,
            "html_url": f"https://github.com/example/react/issues/{index}",
            "title": f"React issue {index}",
            "created_at": timestamp,
            "reactions": {"total_count": index},
        }
        for index, timestamp in enumerate(timestamps, start=1)
    ]
    with patch.object(github, "_resolve_token", return_value=token), patch.object(
        github, "_fetch_json", return_value={"items": raw_items}, autospec=True
    ):
        response = github.search_github("react", "2024-02-01", "2024-02-29")

    items = github.parse_github_response(response)

    assert {item["url"] for item in items} == {
        "https://github.com/example/react/issues/2",
        "https://github.com/example/react/issues/3",
    }
    assert {item["date"] for item in items} == {"2024-02-01", "2024-02-29"}


def test_search_github_title_only_false_omits_in_title():
    with patch.object(github, "_resolve_token", return_value="test-token"), patch.object(
        github, "_fetch_json", return_value={"items": []}, autospec=True
    ) as fetch:
        github.search_github(
            "Claude Code subagents worktrees release",
            "2026-03-01",
            "2026-03-31",
            title_only=False,
        )

    assert fetch.call_count == 2
    for call in fetch.call_args_list:
        params = parse_qs(urlparse(call.args[0]).query)
        assert "in:title" not in params["q"][0]


def test_pipeline_github_retries_without_in_title_when_expanded_query_misses():
    calls = []

    def _fake_search(
        query,
        from_date,
        to_date,
        depth="default",
        token=None,
        *,
        title_only=True,
        deadline=None,
        stopped=None,
    ):
        calls.append((query, title_only, deadline, callable(stopped)))
        if title_only:
            return {
                "items": [],
                "context": {"core": query, "from_date": from_date, "to_date": to_date, "count": 30},
            }
        return {
            "items": [
                {
                    "id": 99,
                    "html_url": "https://github.com/anthropics/claude-code/issues/99",
                    "title": "Claude Code hooks stop firing",
                    "body": "Affects subagents worktrees release flow.",
                    "created_at": "2026-03-15T00:00:00Z",
                    "reactions": {"total_count": 25},
                }
            ],
            "context": {"core": query, "from_date": from_date, "to_date": to_date, "count": 30},
        }

    sq = schema.SubQuery(
        label="primary",
        search_query="Claude Code subagents worktrees release",
        ranking_query="Claude Code",
        sources=["github"],
    )
    import time
    future_deadline = time.monotonic() + 60.0
    with patch.object(github, "resolve_token", return_value=None), patch.object(
        github, "search_github", side_effect=_fake_search
    ):
        items, _artifact = pipeline._retrieve_stream_impl(
            topic="Claude Code",
            subquery=sq,
            source="github",
            config={"_research_deadline": future_deadline},
            depth="default",
            date_range=("2026-03-01", "2026-03-31"),
            runtime=schema.ProviderRuntime(
                reasoning_provider="local",
                planner_model="local",
                rerank_model="local",
            ),
            mock=False,
            raw_topic="Claude Code",
        )

    assert calls == [
        ("Claude Code subagents worktrees release", True, future_deadline, True),
        ("Claude Code subagents worktrees release", False, future_deadline, True),
    ]
    assert len(items) == 1
    assert items[0]["title"] == "Claude Code hooks stop firing"


def test_pipeline_github_does_not_retry_without_in_title_on_error():
    calls = []

    def _fake_search(
        query,
        from_date,
        to_date,
        depth="default",
        token=None,
        *,
        title_only=True,
        deadline=None,
        stopped=None,
    ):
        calls.append(title_only)
        return {
            "items": [],
            "error": "rate limit exceeded",
            "context": {"core": query, "from_date": from_date, "to_date": to_date, "count": 30},
        }

    sq = schema.SubQuery(
        label="primary",
        search_query="Claude Code subagents",
        ranking_query="Claude Code",
        sources=["github"],
    )
    with patch.object(github, "resolve_token", return_value=None), patch.object(
        github, "search_github", side_effect=_fake_search
    ):
        items, _artifact = pipeline._retrieve_stream_impl(
            topic="Claude Code",
            subquery=sq,
            source="github",
            config={},
            depth="default",
            date_range=("2026-03-01", "2026-03-31"),
            runtime=schema.ProviderRuntime(
                reasoning_provider="local",
                planner_model="local",
                rerank_model="local",
            ),
            mock=False,
            raw_topic="Claude Code",
        )

    assert calls == [True]
    assert items == []


def test_pipeline_github_skips_fallback_retry_when_cancelled_or_timed_out():
    import threading
    import time

    for case in ("cancelled", "expired"):
        calls = []
        cancel = threading.Event()
        config = {"_enrich_cancel": cancel}
        if case == "expired":
            config["_research_deadline"] = time.monotonic() + 60.0

        def _fake_search(
            query,
            from_date,
            to_date,
            depth="default",
            token=None,
            *,
            title_only=True,
            deadline=None,
            stopped=None,
        ):
            calls.append(title_only)
            if case == "cancelled":
                cancel.set()
            else:
                config["_research_deadline"] = time.monotonic() - 1.0
            return {
                "items": [],
                "context": {"core": query, "from_date": from_date, "to_date": to_date, "count": 30},
            }

        sq = schema.SubQuery(
            label="primary",
            search_query="Claude Code subagents",
            ranking_query="Claude Code",
            sources=["github"],
        )
        with patch.object(github, "resolve_token", return_value="tok"), patch.object(
            github, "search_github", side_effect=_fake_search
        ), patch.object(github, "enrich_with_comments") as enrich_mock:
            items, _artifact = pipeline._retrieve_stream_impl(
                topic="Claude Code",
                subquery=sq,
                source="github",
                config=config,
                depth="default",
                date_range=("2026-03-01", "2026-03-31"),
                runtime=schema.ProviderRuntime(
                    reasoning_provider="local",
                    planner_model="local",
                    rerank_model="local",
                ),
                mock=False,
                raw_topic="Claude Code",
            )

        assert calls == [True], f"expected no fallback retry for {case}"
        assert items == []
        enrich_mock.assert_not_called()


def test_search_github_clamps_timeout_and_stops_between_partitions():
    import time

    seen_timeouts = []
    stop_flag = {"stopped": False}

    def _fake_fetch(url, token=None, timeout=15, failure_out=None):
        seen_timeouts.append(timeout)
        stop_flag["stopped"] = True
        return {"items": []}

    with patch.object(github, "_resolve_token", return_value="tok"), patch.object(
        github, "_fetch_json", side_effect=_fake_fetch
    ):
        github.search_github(
            "Claude Code",
            "2026-03-01",
            "2026-03-31",
            token="tok",
            title_only=False,
            deadline=time.monotonic() + 2.5,
            stopped=lambda: stop_flag["stopped"],
        )

    assert len(seen_timeouts) == 1
    assert 0 < seen_timeouts[0] <= 2.5


def test_enrich_with_comments_respects_deadline_and_keeps_found_items():
    import threading
    import time

    unblock = threading.Event()
    seen_timeouts = []

    def _slow_comments(issue_url, max_comments=5, timeout=15, *, as_of=None):
        seen_timeouts.append(timeout)
        unblock.wait(timeout=5.0)
        return [{"score": 1, "excerpt": "late", "author": "bob"}]

    items = [
        {
            "id": "GH1",
            "title": "Claude Code hooks stop firing",
            "url": "https://github.com/anthropics/claude-code/issues/99",
            "score": 10,
            "metadata": {},
        }
    ]
    start = time.monotonic()
    try:
        with patch.object(github, "_fetch_item_comments", side_effect=_slow_comments):
            result = github.enrich_with_comments(
                items, depth="default", deadline=start + 0.15
            )
        elapsed = time.monotonic() - start
    finally:
        unblock.set()

    assert len(result) == 1
    assert result[0]["title"] == "Claude Code hooks stop firing"
    assert elapsed < 1.0
    assert seen_timeouts and 0 < seen_timeouts[0] <= 0.2


def test_unauth_stopped_search_reports_timeout_not_rate_limit():
    import time

    with patch.object(github, "_resolve_token", return_value=None), patch.object(
        github, "_fetch_json"
    ) as fetch_mock:
        env = github.search_github(
            "Claude Code",
            "2026-03-01",
            "2026-03-31",
            deadline=time.monotonic() - 1.0,
        )

    fetch_mock.assert_not_called()
    assert env["stopped_reason"] == "deadline exceeded"
    assert "GITHUB_TOKEN" not in env["error"]
    assert "rate limit" not in env["error"]

    sq = schema.SubQuery(
        label="primary",
        search_query="Claude Code",
        ranking_query="Claude Code",
        sources=["github"],
    )
    with patch.object(github, "resolve_token", return_value=None), patch.object(
        github, "search_github", return_value=env
    ):
        items, artifact = pipeline._retrieve_stream_impl(
            topic="Claude Code",
            subquery=sq,
            source="github",
            config={"_research_deadline": time.monotonic() - 1.0},
            depth="default",
            date_range=("2026-03-01", "2026-03-31"),
            runtime=schema.ProviderRuntime(
                reasoning_provider="local",
                planner_model="local",
                rerank_model="local",
            ),
            mock=False,
            raw_topic="Claude Code",
        )
    from lib import health
    assert items == []
    assert artifact["_source_outcome"]["state"] == health.TIMEOUT


def test_pipeline_github_reserves_return_margin_for_comment_enrichment():
    import time

    deadline = time.monotonic() + 5.0
    captured = {}

    def _fake_enrich(items, depth="default", *, deadline=None, stopped=None, to_date=None):
        captured["deadline"] = deadline
        captured["to_date"] = to_date
        return items

    sq = schema.SubQuery(
        label="primary",
        search_query="Claude Code",
        ranking_query="Claude Code",
        sources=["github"],
    )
    response = {
        "items": [
            {
                "id": 99,
                "html_url": "https://github.com/anthropics/claude-code/issues/99",
                "title": "Claude Code hooks stop firing",
                "body": "Body",
                "created_at": "2026-03-15T00:00:00Z",
                "reactions": {"total_count": 25},
            }
        ],
        "context": {"core": "Claude Code", "from_date": "2026-03-01", "to_date": "2026-03-31", "count": 30},
    }
    with patch.object(github, "resolve_token", return_value="tok"), patch.object(
        github, "search_github", return_value=response
    ), patch.object(github, "enrich_with_comments", side_effect=_fake_enrich):
        items, _artifact = pipeline._retrieve_stream_impl(
            topic="Claude Code",
            subquery=sq,
            source="github",
            config={"_research_deadline": deadline},
            depth="default",
            date_range=("2026-03-01", "2026-03-31"),
            runtime=schema.ProviderRuntime(
                reasoning_provider="local",
                planner_model="local",
                rerank_model="local",
            ),
            mock=False,
            raw_topic="Claude Code",
        )

    assert len(items) == 1
    assert captured["deadline"] == deadline - 1.0
    assert captured["to_date"] == "2026-03-31"


@pytest.mark.parametrize(("names", "expected", "kept"), [
    (["future"], "no-results", []),
    (["timeout"], "timeout", []),
    (["json-schema"], "unreachable", []),
    (["usable", "timeout"], "partial", ["acme/usable"]),
    (["release-timeout"], "partial", ["acme/release-timeout"]),
])
def test_pinned_project_lookup_preserves_transport_failures_and_valid_siblings(monkeypatch, names, expected, kept):
    import io
    import json
    from urllib.error import URLError

    def open_request(request, timeout):
        path = urlparse(request.full_url).path
        if path in ("/repos/acme/timeout", "/repos/acme/release-timeout/releases"):
            raise URLError(TimeoutError("TLS handshake timed out"))
        if path == "/repos/acme/json-schema":
            raise URLError(ConnectionRefusedError("connection refused"))
        if path.endswith("/releases"):
            result = [{"tag_name": "v1", "published_at": "2024-03-28"}]
        elif path.startswith("/repos/acme/"):
            result = {"visibility": "public", "created_at": "2024-04-01" if path.endswith("/future") else "2024-01-01"}
        elif path == "/search/issues":
            result = {"total_count": 0, "items": []}
        else:
            pytest.fail(f"Unexpected GitHub request {path}")
        return io.BytesIO(json.dumps(result).encode())

    monkeypatch.setattr(github.http, "open_request", open_request)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    plan = {"intent": "product", "freshness_mode": "balanced_recent", "cluster_mode": "none",
            "subqueries": [{"label": "primary", "search_query": "acme", "ranking_query": "acme", "sources": ["github"]}]}
    report = pipeline.run(
        topic="acme", config={"GITHUB_TOKEN": "dummy-token"}, depth="quick",
        requested_sources=["github"], mock=False, web_backend="none", external_plan=plan,
        github_repos=[f"acme/{name}" for name in names], as_of_date="2024-03-31",
    )
    outcome = report.source_status["github"]
    assert outcome.state == expected and outcome.attempted
    assert [i.container for i in report.items_by_source.get("github", [])] == kept
    if expected == "unreachable":
        assert "connection refused" in outcome.detail and "acme/json-schema" in outcome.detail
    elif expected != "no-results":
        assert "timed out" in outcome.detail and "acme/" in outcome.detail
