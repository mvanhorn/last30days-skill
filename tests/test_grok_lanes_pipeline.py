"""grok's three supplement lanes, wired into the pipeline.

The coverage requirement: for an entity topic the run must return what the
subject said, what others said *to* them, and what others said *about* them by
name. The third is not redundant with the second -- most discussion never
@-mentions the subject, so a mention-only lane structurally cannot reach it.
"""

import inspect
import json
import subprocess

import pytest

import last30days as cli
from lib import pipeline, schema


def _make_supplemental_args(chain_or_backend, monkeypatch, *, topic="Peter Steinberger", x_handle="steipete"):
    import threading
    from lib import bird_x, grok_x, x_api, xquik

    chain = [chain_or_backend] if isinstance(chain_or_backend, str) else list(chain_or_backend)
    monkeypatch.setattr(pipeline.env, "x_backend_chain", lambda _config: chain)
    runtime = schema.ProviderRuntime(
        reasoning_provider="local", planner_model="", rerank_model="",
        x_search_backend=None,
    )
    plan = schema.QueryPlan(
        intent="person",
        freshness_mode="balanced_recent",
        cluster_mode="none",
        raw_topic=topic,
        subqueries=[schema.SubQuery(
            label="primary", search_query=topic, ranking_query=topic,
            sources=["x"], weight=1.0,
        )],
        source_weights={"x": 1.0},
    )
    bundle = schema.RetrievalBundle()
    return dict(
        topic=topic,
        bundle=bundle,
        plan=plan,
        config={"X_BEARER_TOKEN": "tok", "XQUIK_API_KEY": "qtok"},
        depth="default",
        date_range=("2026-07-15", "2026-08-14"),
        runtime=runtime,
        mock=False,
        rate_limited_sources=set(),
        rate_limit_lock=threading.Lock(),
        x_handle=x_handle,
    ), bundle, (grok_x, bird_x, x_api, xquik)


def _x_post(post_id, author, text):
    return {
        "id": post_id,
        "url": f"https://x.com/{author}/status/{post_id}",
        "author_handle": author,
        "text": text,
        "date": "2026-08-12",
        "relevance": 0.9,
        "engagement": {"likes": 50, "reposts": 5, "replies": 2},
    }


def test_grok_runs_all_three_lanes_with_exclude_handles_and_reaches_batch(monkeypatch):
    args, bundle, (grok_x, bird_x, x_api, xquik) = _make_supplemental_args(["grok"], monkeypatch)
    seen = {}

    def fake_from(handles, topic, from_date, to_date, **kwargs):
        seen["from"] = handles
        return [_x_post("1", "steipete", "Peter Steinberger built a tool.")], False

    def fake_about(handles, from_date, to_date, **kwargs):
        seen["about"] = handles
        return [_x_post("2", "dev_a", "Nice release @steipete on Peter Steinberger")], False

    def fake_name(subject, from_date, to_date, **kwargs):
        seen["name"] = (subject, kwargs.get("exclude_handles"))
        return [_x_post("3", "dev_b", "Peter Steinberger shipped something cool")], False

    for mod in (bird_x, x_api, xquik):
        monkeypatch.setattr(mod, "search_handles", lambda *a, **k: pytest.fail(f"{mod.__name__} called"))
        monkeypatch.setattr(mod, "search_mentions", lambda *a, **k: pytest.fail(f"{mod.__name__} called"))
    monkeypatch.setattr(grok_x, "search_handles", fake_from)
    monkeypatch.setattr(grok_x, "search_mentions", fake_about)
    monkeypatch.setattr(grok_x, "search_name", fake_name)

    pipeline._run_supplemental_searches(**args)

    assert seen["from"] == ["steipete"]
    assert seen["about"] == ["steipete"]
    assert seen["name"] == ("Peter Steinberger", ["steipete"])
    assert {item.item_id for item in bundle.items_by_source["x"]} == {"1", "2", "3"}


@pytest.mark.parametrize(
    "chain,expected_idx",
    [
        (["bird", "xapi", "xquik"], 1),
        (["xapi", "xquik"], 2),
        (["xquik"], 3),
    ],
)
def test_handle_lane_priority_and_name_lane_stays_grok_only(monkeypatch, chain, expected_idx):
    args, bundle, mods = _make_supplemental_args(chain, monkeypatch)
    called = []

    def _make_stub(name, is_expected, *, is_grok=False):
        def _stub(*_a, **_k):
            called.append(name)
            if not is_expected:
                pytest.fail(f"unexpected backend called: {name}")
            items = [_x_post(f"{name}-1", "steipete", f"Peter Steinberger {name}")]
            return (items, False) if is_grok else items
        return _stub

    for idx, mod in enumerate(mods):
        monkeypatch.setattr(mod, "search_handles", _make_stub(mod.__name__, idx == expected_idx, is_grok=(idx == 0)))
        monkeypatch.setattr(mod, "search_mentions", _make_stub(f"{mod.__name__}.mentions", idx == expected_idx, is_grok=(idx == 0)))
    monkeypatch.setattr(mods[0], "search_name", lambda *a, **k: pytest.fail("name lane must stay grok-only"))

    pipeline._run_supplemental_searches(**args)

    expected_name = mods[expected_idx].__name__
    assert called == [expected_name, f"{expected_name}.mentions"]
    assert len(bundle.items_by_source["x"]) >= 1


def test_name_lane_failure_does_not_abort_the_run(monkeypatch):
    args, bundle, (grok_x, _bird_x, _x_api, _xquik) = _make_supplemental_args(["grok"], monkeypatch)
    monkeypatch.setattr(
        grok_x, "search_handles",
        lambda *a, **k: ([_x_post("1", "steipete", "Peter Steinberger update")], False),
    )
    monkeypatch.setattr(grok_x, "search_mentions", lambda *a, **k: ([], False))
    monkeypatch.setattr(grok_x, "search_name", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("name boom")))

    pipeline._run_supplemental_searches(**args)

    assert {item.item_id for item in bundle.items_by_source["x"]} == {"1"}
    assert "NAME-lane" in (bundle.errors_by_source.get("x") or "")


def test_name_lane_skips_when_subject_is_blank(monkeypatch):
    args, bundle, (grok_x, _bird_x, _x_api, _xquik) = _make_supplemental_args(
        ["grok"], monkeypatch, topic="   ", x_handle="steipete",
    )
    monkeypatch.setattr(
        grok_x, "search_handles",
        lambda *a, **k: ([_x_post("1", "steipete", "update")], False),
    )
    monkeypatch.setattr(grok_x, "search_mentions", lambda *a, **k: ([], False))
    monkeypatch.setattr(grok_x, "search_name", lambda *a, **k: pytest.fail("blank subject should skip name lane"))

    pipeline._run_supplemental_searches(**args)
    assert {item.item_id for item in bundle.items_by_source["x"]} == {"1"}


def test_by_lane_does_not_and_the_topic_by_default(monkeypatch):
    """A prior defect emptied the from-lane by ANDing the topic into it.

    The `and_topic` parameter now exists for extracted handles that need to
    demonstrate on-topic content, but the default is False (no topic AND).
    """
    from lib import grok_x
    sig = inspect.signature(grok_x.search_handles)
    assert "topic" in sig.parameters
    assert "and_topic" in sig.parameters
    assert sig.parameters["and_topic"].default is False
    queries = []
    post_url = "https://x.com/steipete/status/2087568620465607078"

    def run(cmd, **kwargs):
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "grok 1.0.46 (2765805b9442) [stable]", "")
        prompt = cmd[cmd.index("-p") + 1]
        prefix = "Query (JSON string literal): "
        query_lines = [line[len(prefix):] for line in prompt.splitlines() if line.startswith(prefix)]
        assert len(query_lines) == 1
        queries.append(json.loads(query_lines[0]))
        posts = [{"url": post_url, "text": "Released a new agent toolkit.", "likes": 10}]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(posts), "")

    monkeypatch.setattr(grok_x, "binary_path", lambda: "/dummy/grok")
    monkeypatch.setattr(grok_x.subproc, "run_with_timeout", run)
    for options in ({}, {"and_topic": True}):
        items, revoked = grok_x.search_handles(
            ["steipete"], "Peter Steinberger", "2026-07-14", "2026-08-13", **options
        )
        assert [item["url"] for item in items] == [post_url]
        assert revoked is False

    assert queries == [
        "from:steipete since:2026-07-14 until:2026-08-14",
        "from:steipete Peter Steinberger since:2026-07-14 until:2026-08-14",
    ]



# --- behavioral: the source-text assertions above cannot catch a crash -------

@pytest.mark.parametrize("has_posts", [True, False])
def test_partial_coverage_does_not_raise_on_an_empty_x_source(monkeypatch, has_posts):
    """Regression: partial coverage was recorded via bundle.record_failure with
    the state string "degraded", which is not in SourceOutcome's valid_states.
    With zero Phase-1 X items record_failure passes the caller's state straight
    through, so it raised ValueError and killed the whole run -- on exactly the
    entity topics this feature targets. No source-text assertion could catch
    this; only executing the path does."""
    runtime = schema.ProviderRuntime(
        reasoning_provider="local", planner_model="", rerank_model="",
        x_search_backend="grok",
    )
    monkeypatch.setattr(pipeline.providers, "resolve_runtime", lambda *_args: (runtime, None))
    monkeypatch.setattr(pipeline, "available_sources", lambda *_args, **_kwargs: ["x"])
    monkeypatch.setattr(pipeline.env, "x_backend_chain", lambda _config: ["grok"])
    monkeypatch.setattr(pipeline, "_retrieve_stream_impl", lambda **_kwargs: ([], {}))
    lanes = []

    def from_lane(handles, topic, from_date, to_date, **kwargs):
        lanes.append("by")
        assert handles == ["steipete"]
        assert kwargs["and_topic"] is False
        if not has_posts:
            return [], False
        return [{
            "id": "2087568620465607078",
            "url": "https://x.com/steipete/status/2087568620465607078",
            "author_handle": "steipete",
            "text": "Peter Steinberger released a new agent toolkit.",
            "date": "2026-08-12",
            "relevance": 0.9,
            "engagement": {"likes": 1462, "reposts": 48, "replies": 95},
        }], False

    def empty_lane(name):
        def search(*_args, **_kwargs):
            lanes.append(name)
            return [], False
        return search

    monkeypatch.setattr(pipeline.grok_x, "search_handles", from_lane)
    monkeypatch.setattr(pipeline.grok_x, "search_mentions", empty_lane("mention"))
    monkeypatch.setattr(pipeline.grok_x, "search_name", empty_lane("name"))
    report = pipeline.run(
        topic="Peter Steinberger", config={}, depth="default",
        requested_sources=["x"], x_handle="steipete", web_backend="none",
        as_of_date="2026-08-13",
        external_plan={
            "intent": "general", "freshness_mode": "balanced_recent",
            "cluster_mode": "story", "raw_topic": "Peter Steinberger",
            "source_weights": {"x": 1.0},
            "subqueries": [{"label": "primary", "search_query": "Peter Steinberger",
                            "ranking_query": "Peter Steinberger", "sources": ["x"]}],
        },
    )

    warning = (
        "X partial coverage: mention, name lane(s) returned nothing; "
        "the report may show only one side of this entity."
    )
    assert lanes == ["by", "mention", "name"]
    expected_urls = [
        "https://x.com/steipete/status/2087568620465607078",
    ] if has_posts else []
    assert [item.url for item in report.items_by_source["x"]] == expected_urls
    expected_warnings = [warning] if has_posts else []
    assert report.artifacts.get("x_partial_coverage", []) == expected_warnings
    assert [note for note in report.warnings if note.startswith("X partial coverage:")] == expected_warnings
    assert report.errors_by_source == {}
    assert report.source_status["x"].state == ("ok" if has_posts else "no-results")
    assert report.source_status["x"].items_returned == int(has_posts)
    assert cli._strict_exit_code(report, None, {"LAST30DAYS_STRICT_EXIT": "1"}) == 0


def test_degraded_is_not_a_valid_source_outcome_state():
    """Pins why partial coverage must not go through record_failure."""
    with pytest.raises(ValueError):
        schema.SourceOutcome(
            source="x", state="degraded", items_returned=0, attempted=True,
        )
