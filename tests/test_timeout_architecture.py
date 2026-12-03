"""Timeout architecture: shared X-chain deadline and bounded stream waits."""

from concurrent.futures import Future
from contextlib import contextmanager
import queue
import threading
import time
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import pytest

from lib import health, http, pipeline, render, schema, xai_x


def test_stream_timeouts_are_bounded():
    for name in (
        "STREAM_FUTURE_TIMEOUT_SECONDS",
        "DISCOVERY_FUTURE_TIMEOUT_SECONDS",
        "THIN_RETRY_FUTURE_TIMEOUT_SECONDS",
        "X_CHAIN_DEADLINE_SECONDS",
    ):
        value = getattr(pipeline, name)
        assert 0 < value <= 600, f"{name}={value} must be a finite wall-clock bound"


def test_background_deep_research_outlives_standard_stream_deadline(monkeypatch):
    clock = 0.0
    submitted = {}
    expired = {}

    class StreamFuture(Future):
        def __init__(self, source):
            super().__init__()
            self.source = source

        def cancel(self):
            expired[self.source] = clock
            return super().cancel()

    class SimulatedExecutor:
        def submit(self, fn, **kwargs):
            source = kwargs["source"]
            assert source not in submitted
            submitted[source] = kwargs["config"]["_research_deadline"]
            return StreamFuture(source)

    @contextmanager
    def executor(max_workers):
        yield SimulatedExecutor()

    def wait(futures, *, timeout, return_when):
        nonlocal clock
        clock += timeout
        done = set()
        for future in futures:
            if future.source == "perplexity" and clock >= 200:
                future.set_result((
                    [{
                        "title": "Deadline probe results",
                        "url": "https://example.test/deadline-probe",
                        "date": "2026-08-15",
                        "snippet": "The deadline probe completed after 200 seconds.",
                    }],
                    {"label": "perplexity", "responseId": "deep-complete"},
                ))
                done.add(future)
        return done, futures - done

    monkeypatch.setattr(pipeline, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(pipeline, "_abandoning_executor", executor)
    monkeypatch.setattr(pipeline, "futures_wait", wait)
    report = pipeline.run(
        topic="deadline probe",
        config={"_deep_research": True, "PERPLEXITY_API_KEY": "dummy"},
        depth="quick",
        requested_sources=["reddit", "perplexity"],
        mock=True,
        web_backend="none",
        as_of_date="2026-08-31",
    )

    assert report.source_status["reddit"].state == health.TIMEOUT
    assert expired == {"reddit": 180}
    assert submitted == {"reddit": 180, "perplexity": 600}
    assert report.source_status["perplexity"].state == health.OK
    assert [item.url for item in report.items_by_source["perplexity"]] == [
        "https://example.test/deadline-probe",
    ]
    assert any(
        item.get("responseId") == "deep-complete"
        for item in report.artifacts["grounding"]
    )


def test_fetch_x_backend_forwards_deadline(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        pipeline.grok_x, "search_x",
        lambda *a, **k: (seen.update(grok=k.get("deadline")), {"items": []})[1],
    )
    monkeypatch.setattr(
        pipeline.xai_x, "search_x",
        lambda *a, **k: (seen.update(xai=k.get("deadline_monotonic")), {"items": []})[1],
    )
    monkeypatch.setattr(pipeline.xai_x, "parse_x_response", lambda *a, **k: [])
    monkeypatch.setattr(
        pipeline.xquik, "search_xquik",
        lambda *a, **k: (seen.update(xquik=k.get("deadline")), {"items": []})[1],
    )
    monkeypatch.setattr(pipeline.xquik, "parse_xquik_response", lambda r: [])
    monkeypatch.setattr(
        pipeline.twitterapi_io, "search_twitterapi",
        lambda *a, **k: (seen.update(twitterapi=k.get("deadline")), {"items": []})[1],
    )
    monkeypatch.setattr(pipeline.twitterapi_io, "parse_twitterapi_response", lambda r: [])
    monkeypatch.setattr(
        pipeline.x_api, "search_x",
        lambda *a, **k: (seen.update(xapi=k.get("deadline")), {"items": []})[1],
    )
    monkeypatch.setattr(
        pipeline.bird_x, "search_x",
        lambda *a, **k: (seen.update(bird=k.get("deadline")), {"items": [], "error": ""})[1],
    )
    monkeypatch.setattr(pipeline.bird_x, "parse_bird_response", lambda *a, **k: [])
    monkeypatch.setattr(
        pipeline.xurl_x, "search_x",
        lambda *a, **k: (seen.update(xurl=k.get("deadline")), {"items": [], "error": ""})[1],
    )
    monkeypatch.setattr(pipeline.xurl_x, "parse_x_response", lambda *a, **k: [])
    deadline = time.monotonic() + 90
    cfg = {"XAI_API_KEY": "k", "X_BEARER_TOKEN": "b"}
    monkeypatch.setattr(pipeline.env, "get_xquik_token", lambda c: "q")
    pipeline._fetch_x_backend("grok", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["grok"] == deadline
    pipeline._fetch_x_backend("xai", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["xai"] == deadline
    pipeline._fetch_x_backend("xquik", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["xquik"] == deadline
    pipeline._fetch_x_backend("twitterapi", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["twitterapi"] == deadline
    pipeline._fetch_x_backend("xapi", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["xapi"] == deadline
    pipeline._fetch_x_backend("bird", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["bird"] == deadline
    pipeline._fetch_x_backend("xurl", "q", "2026-08-01", "2026-08-31", "quick", cfg, deadline=deadline)
    assert seen["xurl"] == deadline


def test_x_chain_skips_past_deadline(monkeypatch):
    monkeypatch.setattr(pipeline.env, "x_backend_chain", lambda c: ["xapi", "xquik"])
    calls = []
    monkeypatch.setattr(
        pipeline, "_fetch_x_backend",
        lambda *a, **k: (calls.append(a[0]), ([], "boom"))[1],
    )
    # First monotonic() call sets the deadline, the second (chain check) is past it.
    monkeypatch.setattr(
        pipeline.time, "monotonic",
        mock.Mock(side_effect=[1000.0, 2000.0, 2000.0]),
    )
    plan = mock.Mock()
    plan.domain = "topic"
    items, err = pipeline._fetch_discovery_source(
        "x", plan, from_date="2026-08-01", to_date="2026-08-31",
        depth="quick", mock=False, config={}, keyword_gate=True,
    )
    assert items == []
    assert "budget exhausted" in (err or "")
    assert calls == [], "no backend may start past the shared deadline"


def test_enrich_cancel_skips_network(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    subquery = schema.SubQuery(
        label="primary", search_query="topic",
        ranking_query="topic", sources=["reddit"], weight=1.0,
    )
    items, artifact = pipeline._retrieve_stream_impl(
        topic="topic", subquery=subquery, source="reddit",
        config={"_enrich_cancel": cancel}, depth="quick",
        date_range=("2026-08-01", "2026-08-31"),
        runtime=mock.Mock(), mock=True,
    )
    assert items == []
    assert artifact["_source_outcome"]["state"] == health.TIMEOUT
    assert artifact["_source_outcome"]["attempted"] is False


def test_enrich_cancel_skips_real_transport(monkeypatch):
    """Same early exit with mock=False: no transport call may fire."""
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(
        pipeline.grounding, "web_search",
        mock.Mock(side_effect=AssertionError("transport must not fire")),
    )
    subquery = schema.SubQuery(
        label="primary", search_query="topic",
        ranking_query="topic", sources=["grounding"], weight=1.0,
    )
    items, artifact = pipeline._retrieve_stream_impl(
        topic="topic", subquery=subquery, source="grounding",
        config={"_enrich_cancel": cancel}, depth="quick",
        date_range=("2026-08-01", "2026-08-31"),
        runtime=mock.Mock(), mock=False,
    )
    assert items == []
    assert artifact["_source_outcome"]["state"] == health.TIMEOUT
    assert artifact["_source_outcome"]["attempted"] is False
    assert pipeline.grounding.web_search.call_count == 0


def test_discovery_timeout_records_timeout_partial(monkeypatch):
    monkeypatch.setattr(pipeline, "DISCOVERY_FUTURE_TIMEOUT_SECONDS", 0.05)
    def slow(*a, **k):
        time.sleep(0.4)
        return [], None
    monkeypatch.setattr(pipeline, "_fetch_discovery_source", slow)
    plan = mock.Mock()
    plan.sources = ["reddit"]
    plan.domain = "topic"
    start = time.monotonic()
    bundle = pipeline.nominate_candidates(
        plan, from_date="2026-08-01", to_date="2026-08-31",
        depth="quick", mock=False, config={}, lookback_days=30,
    )
    elapsed = time.monotonic() - start
    assert elapsed < 1.5, f"hung lane must not stall nominate (took {elapsed:.2f}s)"
    outcome = bundle.source_status["reddit"]
    assert outcome.state == health.TIMEOUT


def test_xai_single_attempt_with_deadline(monkeypatch):
    seen = {}
    def fake_post(url, payload, headers=None, **kwargs):
        seen.update(kwargs)
        return {"output": []}
    monkeypatch.setattr(pipeline.xai_x.http, "post", fake_post)
    deadline = time.monotonic() + 90
    xai_x.search_x("k", "m", "topic", "2026-08-01", "2026-08-31", deadline_monotonic=deadline)
    assert seen.get("retries") == 1
    assert seen.get("deadline_monotonic") == deadline


def test_bird_clamps_timeout_to_remaining_deadline(monkeypatch):
    from lib import bird_x
    seen = []
    monkeypatch.setattr(
        bird_x, "_run_bird_search",
        lambda q, count, timeout, deadline=None, top=False: (seen.append(timeout), {"items": [], "error": ""})[1],
    )
    monkeypatch.setattr(bird_x, "parse_bird_response", lambda *a, **k: [])
    bird_x.search_x("topic", "2026-08-01", "2026-08-31", depth="default",
                    deadline=time.monotonic() + 5)
    assert seen, "at least the first search must run"
    assert all(t <= 5 for t in seen), f"per-attempt timeouts must fit the budget: {seen}"


def test_bird_skips_subprocess_past_deadline(monkeypatch):
    from lib import bird_x
    calls = []
    monkeypatch.setattr(
        bird_x, "_run_bird_search",
        lambda *a, **k: (calls.append(a), {"items": [], "error": ""})[1],
    )
    result = bird_x.search_x("topic", "2026-08-01", "2026-08-31",
                             deadline=time.monotonic() - 1)
    assert calls == []
    assert "budget exhausted" in result.get("error", "")


def test_xurl_skips_subprocess_past_deadline(monkeypatch):
    from lib import xurl_x
    calls = []
    monkeypatch.setattr(
        xurl_x.subprocess, "run",
        lambda *a, **k: (calls.append(k.get("timeout")), mock.Mock(returncode=0, stdout="{}", stderr=""))[1],
    )
    result = xurl_x.search_x("topic", deadline=time.monotonic() - 1)
    assert calls == []
    assert "budget exhausted" in result.get("error", "")
    xurl_x.search_x("topic", deadline=time.monotonic() + 5)
    assert calls and calls[-1] <= 5


def test_grok_fanout_respects_cancel(monkeypatch):
    from lib import grok_x
    calls = []
    monkeypatch.setattr(grok_x, "binary_path", lambda: "/usr/bin/grok")
    def fake_run(cmd, **kwargs):
        import subprocess
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "no posts", "")
    monkeypatch.setattr(grok_x.subproc, "run_with_timeout", fake_run)
    cancel = threading.Event()
    cancel.set()
    result = grok_x.search_x("topic", "2026-08-01", "2026-08-31", cancel=cancel)
    assert calls == [], "a cancelled fan-out must not start subprocesses"
    assert result["items"] == []


def test_discovery_xapi_warning_reaches_bundle_artifact(monkeypatch):
    monkeypatch.setattr(pipeline.env, "x_backend_chain", lambda c: ["xapi"])
    monkeypatch.setattr(
        pipeline.x_api, "search_x",
        lambda *a, **k: {"items": [{"id": "1"}], "warning": "window truncated to 7 days"},
    )
    plan = mock.Mock()
    plan.domain = "topic"
    warnings: list[str] = []
    items, err = pipeline._fetch_discovery_source(
        "x", plan, from_date="2026-08-01", to_date="2026-08-31",
        depth="quick", mock=False, config={}, keyword_gate=True,
        warnings=warnings,
    )
    assert items and err is None
    assert warnings == ["X: xapi window truncated to 7 days"]


def test_nominate_surfaces_x_receipts_as_artifact(monkeypatch):
    def fake_source(source, plan, **kwargs):
        warnings = kwargs.get("warnings")
        if warnings is not None:
            warnings.extend(["X: xapi window truncated to 7 days"])
        return [], None
    monkeypatch.setattr(pipeline, "_fetch_discovery_source", fake_source)
    plan = mock.Mock()
    plan.sources = ["x"]
    plan.domain = "topic"
    bundle = pipeline.nominate_candidates(
        plan, from_date="2026-08-01", to_date="2026-08-31",
        depth="quick", mock=False, config={}, lookback_days=30,
    )
    assert bundle.artifacts.get("x_partial_coverage") == ["X: xapi window truncated to 7 days"]


def test_thin_retry_skipped_when_cancelled(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    calls = []
    monkeypatch.setattr(
        pipeline, "_retrieve_stream",
        lambda **k: (calls.append(k.get("source")), ([], {}))[1],
    )
    bundle = schema.RetrievalBundle()
    plan = mock.Mock()
    plan.subqueries = [schema.SubQuery(
        label="primary", search_query="Kanye West",
        ranking_query="Kanye West", sources=["reddit"], weight=1.0,
    )]
    plan.freshness_mode = "breaking"
    pipeline._retry_thin_sources(
        topic="Kanye West", bundle=bundle, plan=plan,
        config={"_enrich_cancel": cancel}, depth="default",
        date_range=("2026-08-01", "2026-08-31"), runtime=mock.Mock(),
        mock=False, rate_limited_sources=set(),
        rate_limit_lock=threading.Lock(),
        settings={"per_stream_limit": 6, "pool_limit": 15, "rerank_limit": 12},
    )
    assert calls == [], "no thin-retry fetch may start once cancelled"


def test_inline_retry_skipped_after_budget_expiry(monkeypatch):
    monkeypatch.setattr(pipeline, "STREAM_FUTURE_TIMEOUT_SECONDS", 0.05)
    retrieve_calls: list[str] = []
    sleep_calls: list[float] = []
    gate = threading.Event()
    def fake_retrieve(**kwargs):
        retrieve_calls.append(kwargs.get("source"))
        if kwargs.get("source") == "reddit":
            gate.wait(0.6)
            return [], {}
        raise http.HTTPError("Service unavailable", status_code=503)
    monkeypatch.setattr(pipeline, "_retrieve_stream", fake_retrieve)
    monkeypatch.setattr(time, "sleep", lambda s: sleep_calls.append(s))
    report = pipeline.run(
        topic="timeout probe",
        config={"LAST30DAYS_REASONING_PROVIDER": "gemini"},
        depth="quick",
        requested_sources=["reddit", "x"],
        mock=True,
    )
    assert retrieve_calls.count("x") == 1, "a timed-out budget must not buy a retry"
    assert sleep_calls == []
    assert report is not None


def test_cancel_set_on_drain_failure(monkeypatch):
    seen: dict = {}
    def fake_run(**kwargs):
        seen["cancel"] = kwargs["config"].get("_enrich_cancel")
        return mock.Mock()
    monkeypatch.setattr(pipeline, "run", fake_run)
    orig_get = queue.Queue.get
    first = {"done": False}
    def flaky_get(self, *a, **k):
        if not first["done"]:
            first["done"] = True
            raise RuntimeError("drain boom")
        return orig_get(self, *a, **k)
    monkeypatch.setattr(queue.Queue, "get", flaky_get)
    nominations = [pipeline.Nomination(name="t", seed_score=1.0)]
    with pytest.raises(RuntimeError, match="drain boom"):
        pipeline.enrich_nominations(nominations, config={}, budget_seconds=5)
    assert seen["cancel"] is not None and seen["cancel"].is_set()


# Hung-lane regressions: the worker blocks far past the budget, so a caller
# that still joins it on executor exit fails the elapsed bound.
HANG_SECONDS = 5.0
RETURN_BOUND_SECONDS = 1.5


def test_nominate_does_not_join_hung_lane(monkeypatch):
    monkeypatch.setattr(pipeline, "DISCOVERY_FUTURE_TIMEOUT_SECONDS", 0.05)
    release = threading.Event()
    def hung(*a, **k):
        release.wait(HANG_SECONDS)
        return [], None
    monkeypatch.setattr(pipeline, "_fetch_discovery_source", hung)
    plan = mock.Mock()
    plan.sources = ["reddit"]
    plan.domain = "topic"
    start = time.monotonic()
    try:
        bundle = pipeline.nominate_candidates(
            plan, from_date="2026-08-01", to_date="2026-08-31",
            depth="quick", mock=False, config={}, lookback_days=30,
        )
        elapsed = time.monotonic() - start
    finally:
        release.set()
    assert elapsed < RETURN_BOUND_SECONDS, f"nominate joined the hung lane ({elapsed:.2f}s)"
    assert bundle.source_status["reddit"].state == health.TIMEOUT


def test_nominate_drops_receipts_from_timed_out_x(monkeypatch):
    monkeypatch.setattr(pipeline, "DISCOVERY_FUTURE_TIMEOUT_SECONDS", 0.05)
    release = threading.Event()
    def x_straggler(source, plan, **kwargs):
        kwargs["warnings"].append("X: straggler receipt")
        release.wait(HANG_SECONDS)
        return [], None
    monkeypatch.setattr(pipeline, "_fetch_discovery_source", x_straggler)
    plan = mock.Mock()
    plan.sources = ["x"]
    plan.domain = "topic"
    try:
        bundle = pipeline.nominate_candidates(
            plan, from_date="2026-08-01", to_date="2026-08-31",
            depth="quick", mock=False, config={}, lookback_days=30,
        )
    finally:
        release.set()
    assert bundle.source_status["x"].state == health.TIMEOUT
    assert "x_partial_coverage" not in bundle.artifacts


def test_run_does_not_join_hung_stream(monkeypatch):
    monkeypatch.setattr(pipeline, "STREAM_FUTURE_TIMEOUT_SECONDS", 0.2)
    release = threading.Event()
    def fake_retrieve(**kwargs):
        if kwargs.get("source") == "reddit":
            release.wait(HANG_SECONDS)
        return [], {}
    monkeypatch.setattr(pipeline, "_retrieve_stream", fake_retrieve)
    start = time.monotonic()
    try:
        report = pipeline.run(
            topic="timeout probe",
            config={"LAST30DAYS_REASONING_PROVIDER": "gemini"},
            depth="quick",
            requested_sources=["reddit", "x"],
            mock=True,
        )
        elapsed = time.monotonic() - start
    finally:
        release.set()
    assert elapsed < RETURN_BOUND_SECONDS + 1.0, f"run() joined the hung stream ({elapsed:.2f}s)"
    assert report.source_status["reddit"].state == health.TIMEOUT


def test_thin_retry_does_not_join_hung_retry(monkeypatch):
    monkeypatch.setattr(pipeline, "THIN_RETRY_FUTURE_TIMEOUT_SECONDS", 0.05)
    release = threading.Event()
    def hung(**kwargs):
        release.wait(HANG_SECONDS)
        return [], {}
    monkeypatch.setattr(pipeline, "_retrieve_stream", hung)
    bundle = schema.RetrievalBundle()
    plan = mock.Mock()
    plan.subqueries = [schema.SubQuery(
        label="primary", search_query="Kanye West",
        ranking_query="Kanye West", sources=["reddit"], weight=1.0,
    )]
    plan.freshness_mode = "breaking"
    start = time.monotonic()
    try:
        pipeline._retry_thin_sources(
            topic="Kanye West", bundle=bundle, plan=plan,
            config={}, depth="default",
            date_range=("2026-08-01", "2026-08-31"), runtime=mock.Mock(),
            mock=False, rate_limited_sources=set(),
            rate_limit_lock=threading.Lock(),
            settings={"per_stream_limit": 6, "pool_limit": 15, "rerank_limit": 12},
        )
        elapsed = time.monotonic() - start
    finally:
        release.set()
    assert elapsed < RETURN_BOUND_SECONDS, f"thin retry joined the hung lane ({elapsed:.2f}s)"
    assert bundle.source_status["reddit"].state == health.TIMEOUT


@pytest.mark.parametrize("stop_at", ["hashtag", "profile", "keyword", "transcript", "comments", "empty", "complete"])
def test_tiktok_budget_preserves_results_in_report(monkeypatch, stop_at):
    """The lane must return its videos before the outer future discards them."""
    from lib import tiktok

    now = [1000.0]
    calls = []
    topic = "travel storytelling"
    plan = schema.QueryPlan(
        raw_topic=topic, intent="opinion", freshness_mode="balanced_recent",
        cluster_mode="debate", source_weights={"tiktok": 1.0},
        subqueries=[schema.SubQuery(
            label="primary", search_query=topic, ranking_query=topic, sources=["tiktok"],
        )],
    )
    runtime = schema.ProviderRuntime(
        reasoning_provider="native", planner_model="", rerank_model="", x_search_backend="none",
    )
    raw = {
        "aweme_id": "1", "desc": topic, "author": {"unique_id": "traveler"},
        "statistics": {"play_count": 100},
    }
    endpoints = {
        "hashtag": "/search/hashtag", "profile": "/profile/videos",
        "keyword": "/search/keyword", "transcript": "/video/transcript",
        "comments": "/video/comments", "empty": "/search/hashtag",
    }

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        should_stop = url.endswith(endpoints.get(stop_at, "not-an-endpoint"))
        if stop_at == "hashtag":
            should_stop = should_stop and len(calls) == 2
        if should_stop:
            deadline = kwargs.get("deadline_monotonic")
            # Without a shared deadline the request finishes after the stream cap.
            now[0] = deadline if deadline is not None else 1007.0
            raise http.DeadlineExceeded()
        if url.endswith("/video/transcript"):
            return {"transcript": "travel storytelling transcript"}
        if url.endswith("/video/comments"):
            return {"comments": [{"text": "great travel storytelling", "digg_count": 5}]}
        return {"aweme_list": [raw], "search_item_list": [{"aweme_info": raw}]}

    monkeypatch.setattr(pipeline, "STREAM_FUTURE_TIMEOUT_SECONDS", 6.0)
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda *a: (runtime, None))
    monkeypatch.setattr(pipeline, "available_sources", lambda *a, **k: ["tiktok"])
    monkeypatch.setattr(pipeline.planner, "plan_query", lambda **k: plan)
    monkeypatch.setattr(pipeline, "_retry_thin_sources", mock.Mock())
    monkeypatch.setattr(tiktok.http, "get", fake_get)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    cancel = threading.Event()
    report = pipeline.run(
        topic=topic, config={
            "SCRAPECREATORS_API_KEY": "dummy-key",
            "INCLUDE_SOURCES": "tiktok,tiktok_comments", "_enrich_cancel": cancel,
        }, depth="quick", requested_sources=["tiktok"],
        tiktok_hashtags=["travel", "slow", "unused"], tiktok_creators=["traveler"],
        internal_subrun=True,
    )
    items = report.items_by_source.get("tiktok", [])
    outcome = report.source_status["tiktok"]
    if stop_at == "empty":
        assert items == []
        assert outcome.state == health.TIMEOUT
    else:
        assert len(items) == 1, "videos collected before the slow request must survive"
        assert outcome.state == (health.OK if stop_at == "complete" else schema.PARTIAL)
        if stop_at in ("comments", "complete"):
            assert items[0].snippet == "travel storytelling transcript"
    assert calls
    assert all(call[1].get("deadline_monotonic") == 1005.0 for call in calls)
    assert all(call[1].get("cancel") is cancel for call in calls)
    if stop_at != "complete":
        assert "timed out" in outcome.detail.lower()
        expected_calls = {"empty": 1, "hashtag": 2, "profile": 4, "keyword": 5,
                          "transcript": 6, "comments": 7}
        assert len(calls) == expected_calls[stop_at], "no new calls may start after the budget stop"
    else:
        assert report.errors_by_source == {}
        assert items[0].metadata["top_comments"][0]["excerpt"] == "great travel storytelling"


def test_tiktok_returns_videos_before_stalled_transport_is_released(monkeypatch):
    release = threading.Event()
    transport_finished = threading.Event()
    calls = []
    raw = {"aweme_id": "1", "desc": "travel storytelling", "author": {"unique_id": "traveler"}}

    def open_request(request, timeout):
        calls.append(request.full_url)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        if len(calls) == 1:
            response.read.return_value = b'{"aweme_list": [{"aweme_id": "1", "desc": "travel storytelling", "author": {"unique_id": "traveler"}}]}'
        else:
            def held_read(size=-1):
                try:
                    release.wait(HANG_SECONDS)
                    return b"{}"
                finally:
                    transport_finished.set()
            response.read.side_effect = held_read
        return response

    monkeypatch.setattr(pipeline, "STREAM_FUTURE_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(http, "_open_request", open_request)
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda *a: (
        schema.ProviderRuntime(reasoning_provider="native", planner_model="", rerank_model=""), None,
    ))
    monkeypatch.setattr(pipeline, "available_sources", lambda *a, **k: ["tiktok"])
    monkeypatch.setattr(pipeline.planner, "plan_query", lambda **k: schema.QueryPlan(
        raw_topic=raw["desc"], intent="opinion", freshness_mode="balanced_recent",
        cluster_mode="debate", source_weights={"tiktok": 1.0},
        subqueries=[schema.SubQuery(label="primary", search_query=raw["desc"],
                                   ranking_query=raw["desc"], sources=["tiktok"])],
    ))
    monkeypatch.setattr(pipeline, "_retry_thin_sources", mock.Mock())
    try:
        report = pipeline.run(
            topic=raw["desc"], config={"SCRAPECREATORS_API_KEY": "dummy-key"}, depth="quick",
            requested_sources=["tiktok"], tiktok_hashtags=["travel", "slow"], internal_subrun=True,
        )
        assert not release.is_set()
        assert len(report.items_by_source.get("tiktok", [])) == 1
        assert report.source_status["tiktok"].state == schema.PARTIAL
        assert len(calls) == 2
    finally:
        release.set()
        assert transport_finished.wait(2), "the held transport must finish before the test exits"


def _interstitial():
    from lib.subproc import SubprocResult
    return SubprocResult(returncode=0, stdout="<!DOCTYPE html><html>blocked</html>", stderr="")


def test_bird_decode_retry_skipped_when_delay_exceeds_budget(monkeypatch):
    from lib import bird_x
    timeouts, sleeps = [], []
    monkeypatch.setattr(
        bird_x, "_invoke_bird_subprocess",
        lambda q, c, timeout, top=False, **_kwargs: (timeouts.append(timeout), (_interstitial(), None))[1],
    )
    monkeypatch.setattr(bird_x.time, "sleep", lambda s: sleeps.append(s))
    response = bird_x._run_bird_search(
        "q", count=10, timeout=60,
        deadline=time.monotonic() + bird_x.JSON_DECODE_RETRY_DELAY - 2,
    )
    assert timeouts == [60] and sleeps == [], "no retry may start without budget for it"
    assert "budget exhausted" in response["error"]
    assert bird_x.classify_run_failure(response["error"]) == health.SCHEMA_DRIFT


def test_bird_decode_retry_reclamps_timeout_to_remaining_budget(monkeypatch):
    from lib import bird_x
    timeouts = []
    monkeypatch.setattr(
        bird_x, "_invoke_bird_subprocess",
        lambda q, c, timeout, top=False, **_kwargs: (timeouts.append(timeout), (_interstitial(), None))[1],
    )
    monkeypatch.setattr(bird_x.time, "sleep", lambda s: None)
    bird_x._run_bird_search("q", count=10, timeout=60, deadline=time.monotonic() + 30)
    assert len(timeouts) == 2
    assert timeouts[0] == 60 and timeouts[1] <= 30, f"retry must fit the budget: {timeouts}"


def test_bird_budget_stop_keeps_clean_empty_outcome(monkeypatch):
    from lib import bird_x
    deadline = time.monotonic() + 30
    calls = []
    def fake_run(query, count, timeout, deadline=None, top=False):
        calls.append(query)
        monkeypatch.setattr(bird_x.time, "monotonic", lambda: deadline + 1)
        return {"items": []}
    monkeypatch.setattr(bird_x, "_run_bird_search", fake_run)
    response = bird_x.search_x(
        "multi word agent topic", "2026-08-01", "2026-08-31", deadline=deadline,
    )
    assert len(calls) == 1, "zero-result retries must not start past the deadline"
    assert response == {
        "items": [],
        "warning": "Partial coverage: optional zero-result retries skipped because the search budget was exhausted.",
    }, f"clean no-results must carry a coverage warning without an error: {response}"


@pytest.mark.parametrize("entrypoint", ["research", "discovery"])
@pytest.mark.parametrize("outcome", ["budget-stop", "complete", "first-failure"])
def test_bird_budget_warning_reaches_report(monkeypatch, entrypoint, outcome):
    topic = f"Widget compiler development {uuid4().hex}"
    now = [1000.0]
    calls = []
    config = {
        "LAST30DAYS_X_BACKEND": "bird", "AUTH_TOKEN": "dummy", "CT0": "dummy",
        "_research_deadline": 1005.0,
    }
    plan = schema.QueryPlan(
        raw_topic=topic, intent="opinion", freshness_mode="balanced_recent",
        cluster_mode="debate", source_weights={"x": 1.0},
        subqueries=[schema.SubQuery(
            label="primary", search_query=topic, ranking_query=topic, sources=["x"],
        )],
    )
    runtime = schema.ProviderRuntime(
        reasoning_provider="native", planner_model="", rerank_model="",
        x_search_backend="bird",
    )

    def bird_search(query, count, timeout, deadline=None, **kwargs):
        calls.append((query, timeout, deadline))
        if outcome != "complete":
            now[0] = deadline - 0.5
        if outcome == "first-failure":
            return {"items": [], "error": "Invalid JSON response (anti-bot interstitial)"}
        return {"items": []}

    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda *a: (runtime, None))
    monkeypatch.setattr(pipeline, "available_sources", lambda *a, **k: ["x"])
    monkeypatch.setattr(pipeline.env, "_x_backend_available", lambda backend, *a: backend == "bird")
    monkeypatch.setattr(pipeline.planner, "plan_query", lambda **k: plan)
    monkeypatch.setattr(pipeline.bird_x, "_run_bird_search", bird_search)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    assert pipeline.env.x_backend_chain(config) == ["bird"]

    if entrypoint == "discovery":
        report = pipeline.run_discover(
            domain=topic, config=config, depth="quick", requested_sources=["x"],
        )
        compact = render.render_discovery(report)
        assert report.topics == []
    else:
        report = pipeline.run(
            topic=topic, config=config, depth="quick", requested_sources=["x"],
            internal_subrun=True,
        )
        compact = render.render_compact(report)
        assert report.items_by_source.get("x", []) == []
        if outcome == "first-failure":
            assert "Invalid JSON response" in report.errors_by_source["x"]
        else:
            assert report.errors_by_source == {}

    receipts = [warning for warning in report.warnings if "search budget" in warning]
    if outcome == "budget-stop":
        assert len(calls) == 1
        assert calls[0][1:] == (5, 1005.0)
        assert report.source_status["x"].state == schema.NO_RESULTS
        assert receipts == [
            "X: bird Partial coverage: optional zero-result retries skipped because the search budget was exhausted."
        ]
        assert receipts[0] in compact
    elif outcome == "complete":
        assert len(calls) > 1
        assert report.source_status["x"].state == schema.NO_RESULTS
        assert receipts == []
        assert "search budget" not in compact
    else:
        assert len(calls) == 1
        assert report.source_status["x"].state == health.SCHEMA_DRIFT
        assert "Invalid JSON response" in report.source_status["x"].detail
        assert receipts == []
