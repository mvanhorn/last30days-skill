"""Regression tests for X operator stripping warnings, Grok sanitization, and --min-likes."""

from __future__ import annotations

from unittest import mock

import pytest

import last30days
from lib import bird_x, grok_x, pipeline, schema, subproc, x_envelope


def test_bird_dropped_topic_operators_and_warning():
    dropped = bird_x.dropped_topic_operators(
        'Claude Code tips min_faves:200 lang:en -filter:replies "from:quoted" Docker:'
    )
    assert dropped == ["min_faves:200", "lang:en", "-filter:replies"]

    with mock.patch.object(
        bird_x.subproc,
        "run_with_timeout",
        autospec=True,
        return_value=subproc.SubprocResult(returncode=0, stdout='{"items": []}', stderr=""),
    ):
        resp = bird_x.search_x(
            "Claude Code tips min_faves:200 lang:en -filter:replies",
            "2026-12-01",
            "2026-12-29",
        )
    assert "warning" in resp
    assert "min_faves:200" in resp["warning"]
    assert "lang:en" in resp["warning"]
    assert "-filter:replies" in resp["warning"]
    assert "--min-likes" in resp["warning"]


def test_bird_min_likes_adds_min_faves_to_query_and_retries():
    built = bird_x.build_topic_query(
        "Claude Code tips", "2026-12-01", "2026-12-29", min_likes=200
    )
    assert "min_faves:200" in built
    assert "since:2026-12-01" in built
    assert "until:2026-12-30" in built

    zero = bird_x.build_topic_query(
        "Claude Code tips", "2026-12-01", "2026-12-29", min_likes=0
    )
    assert "min_faves:" not in zero

    with mock.patch.object(
        bird_x.subproc,
        "run_with_timeout",
        autospec=True,
        return_value=subproc.SubprocResult(returncode=0, stdout='{"items": []}', stderr=""),
    ) as run:
        bird_x.search_x(
            "multi-agent autonomous mission",
            "2026-12-01",
            "2026-12-29",
            min_likes=200,
        )
    queries = [call.args[0][-1] for call in run.call_args_list]
    assert len(queries) >= 2
    assert all("min_faves:200" in q for q in queries)


def test_grok_sanitizes_operators_and_skips_operator_only_topic():
    variants = grok_x._fanout_queries(
        "from:someone since:2020 lang:en -spam Claude Code",
        "2026-12-01",
        "2026-12-29",
        4,
        min_likes=200,
    )
    assert len(variants) == 4
    assert len(set(variants)) == 4
    for q in variants:
        assert "from:" not in q
        assert "since:2020" not in q
        assert "lang:" not in q
        assert "-spam" not in q
        assert ("min_faves:200" in q) or ("min_faves:400" in q)
        assert "min_faves:5" not in q
        assert "Claude Code" in q

    # Operator-only topic must never start a Grok subprocess.
    assert grok_x._fanout_queries("since:2020 lang:en -spam OR", "2026-12-01", "2026-12-29", 4) == []
    with mock.patch.object(grok_x, "_run_query") as run_q:
        res = grok_x.search_x("since:2020 lang:en -spam OR", "2026-12-01", "2026-12-29")
    run_q.assert_not_called()
    assert res["items"] == []
    assert "warning" in res
    assert "since:2020" in res["warning"]


def test_filter_x_min_likes_enforces_floor_and_rejects_missing_likes():
    def _x_item(item_id: str, likes):
        eng = {} if likes is None else {"likes": likes}
        return schema.SourceItem(
            item_id=item_id,
            source="x",
            title=f"Post {item_id}",
            body=f"Post {item_id}",
            url=f"https://x.com/user/status/{item_id}",
            author="user",
            published_at="2026-12-20",
            engagement=eng,
        )

    items = [
        _x_item("1", 50),
        _x_item("2", 200),
        _x_item("3", 450),
        _x_item("4", None),
        _x_item("5", True),
        _x_item("6", float("nan")),
    ]
    kept = pipeline._filter_x_min_likes(items, 200)
    assert [it.item_id for it in kept] == ["2", "3"]
    assert len(pipeline._filter_x_min_likes(items, 0)) == len(items)
    assert len(pipeline._filter_x_min_likes(items, None)) == len(items)


def test_pipeline_min_likes_filters_host_envelope_items():
    envelope = x_envelope.Envelope(
        path="/tmp/x-posts.json",
        sha256="deadbeef",
        status="ok",
        error_category="",
        provider="host",
        window=("2026-12-01", "2026-12-29"),
        topic_items=[
            {
                "id": "101",
                "text": "Claude Code tip with low likes",
                "url": "https://x.com/a/status/101",
                "author_handle": "a",
                "date": "2026-12-20",
                "engagement": {"likes": 42, "reposts": 3, "replies": 1},
            },
            {
                "id": "102",
                "text": "Claude Code tip with high likes",
                "url": "https://x.com/b/status/102",
                "author_handle": "b",
                "date": "2026-12-20",
                "engagement": {"likes": 350, "reposts": 40, "replies": 12},
            },
            {
                "id": "103",
                "text": "Claude Code tip with missing likes",
                "url": "https://x.com/c/status/103",
                "author_handle": "c",
                "date": "2026-12-20",
                "engagement": {},
            },
        ],
        lane_calls=[],
        counters={"topic": 3},
        accepted=3,
        total=3,
        lane_counts={},
        call_lanes=[],
    )
    report = pipeline.run(
        topic="Claude Code",
        config={},
        depth="quick",
        requested_sources=["x"],
        mock=False,
        x_posts=envelope,
        min_likes=200,
    )
    x_items = report.items_by_source.get("x", [])
    assert [it.url for it in x_items] == ["https://x.com/b/status/102"]


def test_pipeline_min_likes_enforces_floor_on_fallback_backend():
    fallback_items = [
        {
            "id": "201",
            "text": "Claude Code tip below floor",
            "url": "https://x.com/low/status/201",
            "author_handle": "low",
            "date": "2026-12-20",
            "engagement": {"likes": 118, "reposts": 2, "replies": 0},
        },
        {
            "id": "202",
            "text": "Claude Code tip above floor",
            "url": "https://x.com/high/status/202",
            "author_handle": "high",
            "date": "2026-12-20",
            "engagement": {"likes": 250, "reposts": 25, "replies": 4},
        },
        {
            "id": "203",
            "text": "Claude Code tip without likes",
            "url": "https://x.com/none/status/203",
            "author_handle": "none",
            "date": "2026-12-20",
            "engagement": {},
        },
    ]
    with (
        mock.patch.object(pipeline.env, "x_backend_chain", return_value=["bird", "xquik"]),
        mock.patch.object(
            pipeline,
            "_attempt_x_backend_memo",
            side_effect=[
                ([], "bird failed", pipeline.health.ERROR),
                (fallback_items, "", pipeline.health.OK),
            ],
        ),
    ):
        report = pipeline.run(
            topic="Claude Code",
            config={},
            depth="quick",
            requested_sources=["x"],
            mock=False,
            min_likes=200,
        )
    x_items = report.items_by_source.get("x", [])
    assert [it.url for it in x_items] == ["https://x.com/high/status/202"]


def test_cache_options_and_hosted_guard_include_min_likes():
    parser = last30days.build_parser()
    ns_default = parser.parse_args(["Claude Code"])
    ns_default._explicit_options = set()
    ns_200 = parser.parse_args(["Claude Code", "--min-likes", "200"])
    ns_200._explicit_options = {"min_likes"}

    assert last30days._cache_research_options(ns_default)["min_likes"] is None
    assert last30days._cache_research_options(ns_200)["min_likes"] == 200
    assert (
        last30days._cache_research_options(ns_200, supplied_only=True)["min_likes"] == 200
    )
    assert "--min-likes" in last30days._unsupported_hosted_options(ns_200)

    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["Claude Code", "--min-likes", "-1"])
    assert exc.value.code == 2


def test_min_likes_filters_before_quick_stream_limit_so_qualifying_post_survives():
    # Six fresher posts below 200 likes would otherwise fill the quick stream limit (6)
    # and evict the 7th older qualifying post before a late filter ran.
    raw_items = [
        {
            "id": str(300 + i),
            "text": f"Claude Code fresh tip {i}",
            "url": f"https://x.com/u{i}/status/{300 + i}",
            "author_handle": f"u{i}",
            "date": "2026-12-28",
            "engagement": {"likes": 10 + i, "reposts": 0, "replies": 0},
        }
        for i in range(6)
    ] + [
        {
            "id": "399",
            "text": "Claude Code older qualifying tip",
            "url": "https://x.com/qual/status/399",
            "author_handle": "qual",
            "date": "2026-12-05",
            "engagement": {"likes": 250, "reposts": 20, "replies": 5},
        }
    ]
    with (
        mock.patch.object(pipeline.env, "x_backend_chain", return_value=["xquik"]),
        mock.patch.object(
            pipeline,
            "_attempt_x_backend_memo",
            return_value=(raw_items, "", pipeline.health.OK),
        ),
    ):
        report = pipeline.run(
            topic="Claude Code",
            config={},
            depth="quick",
            requested_sources=["x"],
            mock=False,
            min_likes=200,
        )
    x_items = report.items_by_source.get("x", [])
    assert [it.url for it in x_items] == ["https://x.com/qual/status/399"]


def test_min_likes_rejected_in_drill_and_discover_modes(capsys):
    parser = last30days.build_parser()
    drill_args = parser.parse_args(["--drill", "1", "--min-likes", "200"])
    assert last30days._run_drill(drill_args, {}) == 2
    assert "--min-likes cannot be used with --drill" in capsys.readouterr().err

    discover_args = parser.parse_args(["--discover", "AI agents", "--min-likes", "200"])
    assert last30days._main(parser, discover_args, []) == 2
    assert "--min-likes cannot be used with --discover" in capsys.readouterr().err
