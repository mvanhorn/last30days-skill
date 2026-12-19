"""Unavailable external-plan sources must never broaden retrieval."""

import json
import sys
from unittest.mock import patch

import pytest

import last30days as cli
from lib import pipeline, planner


def plan_with(*source_lists):
    return {
        "intent": "opinion",
        "freshness_mode": "balanced_recent",
        "cluster_mode": "debate",
        "subqueries": [
            {"label": f"part-{i}", "search_query": "test topic", "ranking_query": "test topic",
             "sources": sources, "weight": 1.0}
            for i, sources in enumerate(source_lists)
        ],
    }


@pytest.mark.parametrize(("depth", "listed", "excluded", "omitted", "expected"), [
    ("default", False, False, False, True),
    ("deep", False, False, False, True),
    ("quick", False, False, False, False),
    ("quick", True, False, False, True),
    ("default", True, True, False, False),
    ("default", False, False, True, False),
])
def test_trendshift_opt_in_with_host_plan(monkeypatch, depth, listed, excluded, omitted, expected):
    config = {"INCLUDE_SOURCES": "trendshift"}
    if excluded:
        config["EXCLUDE_SOURCES"] = "trendshift"
    plan = plan_with(["reddit", "trendshift"] if listed else ["reddit"])
    if omitted:
        plan["omit_sources"] = ["trendshift"]
    available = pipeline.available_sources(config, None, x_pending=False)
    monkeypatch.setattr(pipeline, "MOCK_AVAILABLE_SOURCES", available)
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic="test topic", config=config, mock=True, web_backend="none",
            depth=depth, external_plan=plan,
        )
    assert ("trendshift" in report.query_plan.subqueries[0].sources) is expected
    assert any(call.kwargs["source"] == "trendshift" for call in retrieve.call_args_list) is expected


@pytest.mark.parametrize("depth", ["quick", "default", "deep"])
def test_all_unavailable_fails_before_retrieval(depth, capsys):
    with patch.object(pipeline, "_retrieve_stream") as retrieve:
        with pytest.raises(ValueError, match="No available planned sources"):
            pipeline.run(
                topic="test topic", config={}, mock=True, web_backend="none",
                requested_sources=["reddit", "hackernews"], depth=depth,
                external_plan=plan_with(["instagram"]),
            )
    retrieve.assert_not_called()
    assert "part-0" in capsys.readouterr().err


@pytest.mark.parametrize("depth", ["quick", "default", "deep"])
def test_mixed_plan_skips_empty_subquery_without_expansion(depth, capsys):
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic="test topic", config={}, mock=True, web_backend="none",
            requested_sources=["reddit", "hackernews"], depth=depth,
            external_plan=plan_with(["instagram"], ["reddit", "instagram"]),
        )
    assert report.query_plan.subqueries[0].label == "part-1"
    assert report.query_plan.subqueries[0].sources == ["reddit"]
    assert retrieve.call_args_list
    assert {call.kwargs["source"] for call in retrieve.call_args_list} == {"reddit"}
    assert "part-0" in capsys.readouterr().err


def test_internal_empty_intersection_retains_fallback():
    plan = planner._sanitize_plan(
        plan_with(["instagram"]), "test topic", ["reddit", "hackernews"], None, "default",
    )
    assert plan.subqueries[0].sources == ["reddit", "hackernews"]


def _planned(report):
    """Subquery sources minus the installed/opted-in lanes the engine backfills."""
    return [
        [s for s in sq.sources if s not in planner.HOST_PLAN_BACKFILL_SOURCES]
        for sq in report.query_plan.subqueries
    ]


def _run_with_plan(topic, plan, depth="default", **kwargs):
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic=topic, config={}, mock=True, web_backend="none",
            depth=depth, external_plan=plan, **kwargs,
        )
    return report, {call.kwargs["source"] for call in retrieve.call_args_list}


def test_host_plan_on_company_topic_does_not_gain_jobs():
    report, fetched = _run_with_plan(
        "Listen Labs", plan_with(["reddit", "youtube"], ["hackernews"]),
    )
    assert _planned(report) == [["reddit", "youtube"], ["hackernews"]]
    assert "jobs" not in fetched
    assert "jobs" not in report.source_status


def test_host_plan_naming_jobs_keeps_it_on_non_company_topic():
    report, fetched = _run_with_plan(
        "test topic", plan_with(["reddit", "jobs"], ["hackernews"]),
    )
    assert _planned(report) == [["reddit", "jobs"], ["hackernews"]]
    assert "jobs" in fetched


def test_host_plan_naming_jobs_does_not_override_excluded_jobs():
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic="test topic", config={"EXCLUDE_SOURCES": "jobs"}, mock=True,
            web_backend="none", depth="default",
            external_plan=plan_with(["reddit", "jobs"], ["hackernews"]),
        )
    fetched = {call.kwargs["source"] for call in retrieve.call_args_list}
    assert _planned(report) == [["reddit"], ["hackernews"]]
    assert "jobs" not in fetched


def test_hiring_mode_adds_jobs_to_host_plan_without_it():
    report, fetched = _run_with_plan(
        "Listen Labs", plan_with(["reddit"], ["hackernews"]),
        hiring_signals_mode=True,
    )
    assert len(report.query_plan.subqueries) == 2
    assert all("jobs" in sq.sources for sq in report.query_plan.subqueries)
    assert "jobs" in fetched


def test_hiring_mode_does_not_duplicate_jobs_already_in_host_plan():
    report, _ = _run_with_plan(
        "Listen Labs", plan_with(["reddit", "jobs"], ["jobs"]),
        hiring_signals_mode=True,
    )
    assert len(report.query_plan.subqueries) == 2
    assert all(sq.sources.count("jobs") == 1 for sq in report.query_plan.subqueries)


def test_host_plan_gains_installed_lanes_it_never_named(capsys):
    report, fetched = _run_with_plan(
        "test topic", plan_with(["reddit", "youtube"], ["hackernews"]),
        requested_sources=["reddit", "youtube", "hackernews", "digg", "arxiv"],
    )
    assert [sq.sources for sq in report.query_plan.subqueries] == [
        ["reddit", "youtube", "digg", "arxiv"], ["hackernews"],
    ]
    assert {"digg", "arxiv"} <= fetched
    assert "digg, arxiv" in capsys.readouterr().err


@pytest.mark.parametrize("depth", ["default", "deep"])
def test_host_plan_can_omit_specific_installed_lanes(depth, capsys):
    plan = dict(plan_with(["reddit"], ["hackernews"]), omit_sources=["arxiv", "devto"])
    report, fetched = _run_with_plan(
        "test topic", plan, depth=depth,
        requested_sources=["reddit", "hackernews", "digg", "arxiv", "devto"],
    )
    assert [sq.sources for sq in report.query_plan.subqueries] == [
        ["reddit", "digg"], ["hackernews"],
    ]
    assert fetched == {"reddit", "hackernews", "digg"}
    assert {"arxiv", "devto"}.isdisjoint(report.query_plan.source_weights)
    assert "part-0: digg" in capsys.readouterr().err


def test_omitted_trustpilot_is_not_probed_or_backfilled():
    plan = dict(plan_with(["reddit"]), omit_sources=["trustpilot"])
    with patch.object(pipeline.trustpilot, "can_run_now") as can_run:
        report, fetched = _run_with_plan("test topic", plan)
    can_run.assert_not_called()
    assert "trustpilot" not in report.query_plan.subqueries[0].sources
    assert "trustpilot" not in fetched


@pytest.mark.parametrize("mode", ["--mock", "--diagnose", "--preflight"])
def test_cli_omission_skips_trustpilot_readiness_check(mode, tmp_path, capsys):
    plan = dict(plan_with(["reddit"]), omit_sources=["trustpilot"])
    config = {"EXCLUDE_SOURCES": "digg"}
    with (
        patch.object(sys, "argv", [
            "last30days.py", "test topic", mode, "--no-browser-cookies",
            "--plan", json.dumps(plan), "--search", "reddit,trustpilot",
            "--emit", "json", "--save-dir", str(tmp_path),
        ]),
        patch.object(cli.env, "get_config", return_value=config),
        patch.object(pipeline, "which", side_effect=lambda command: command),
        patch.object(pipeline.trustpilot, "can_run_now", return_value={"can_run": True}) as can_run,
    ):
        assert cli.main() == 0
    payload = json.loads(capsys.readouterr().out)
    can_run.assert_not_called()
    assert config["EXCLUDE_SOURCES"] == "digg"
    if mode == "--diagnose":
        assert not payload["trustpilot_can_run"]
        assert {"digg", "trustpilot"}.isdisjoint(payload["available_sources"])
    elif mode == "--preflight":
        assert {"digg", "trustpilot"}.isdisjoint(payload["network"]["available_sources"])


@pytest.mark.parametrize(
    "omissions", ["arxiv", None, [True], [["arxiv"]], ["arxive"], ["amazon"]],
)
def test_host_plan_rejects_invalid_omissions(omissions):
    with pytest.raises(ValueError, match="omit_sources"):
        planner.validate_external_plan(dict(plan_with(["reddit"]), omit_sources=omissions))


def test_host_plan_rejects_omitting_a_source_named_by_a_subquery():
    plan = dict(plan_with(["reddit"], ["arxiv"]), omit_sources=["arxiv"])
    with pytest.raises(ValueError, match="omit_sources.*arxiv"):
        planner.validate_external_plan(plan)


def test_host_plan_lane_named_in_secondary_subquery_is_not_duplicated():
    report, _ = _run_with_plan(
        "test topic", plan_with(["reddit"], ["digg"]),
        requested_sources=["reddit", "digg"],
    )
    assert [sq.sources for sq in report.query_plan.subqueries] == [["reddit"], ["digg"]]


def test_host_plan_backfill_only_adds_available_lanes():
    # EXCLUDE_SOURCES and --search filter ``available`` before the backfill runs.
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "test topic", ["reddit"], None, "default",
        honor_plan_sources=True,
    )
    pipeline._ensure_unplanned_lanes_in_host_plan(plan, ["reddit"])
    assert plan.subqueries[0].sources == ["reddit"]


@pytest.mark.parametrize("config, requested, backfilled", [
    ({"TREG_API_KEY": "k", "TREG_DISCLOSURE": "accepted"}, None, False),
    ({"TREG_API_KEY": "k", "TREG_DISCLOSURE": "accepted", "INCLUDE_SOURCES": "linkedin"}, None, True),
    ({"TREG_API_KEY": "k", "TREG_DISCLOSURE": "accepted"}, ["reddit", "linkedin"], True),
    ({"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "linkedin"}, None, True),
])
def test_host_plan_backfills_linkedin_only_when_asked_for(config, requested, backfilled):
    # An accepted treg key alone makes LinkedIn available, but the host decides
    # when it is relevant: leaving it out of the plan keeps it off.
    available = ["reddit", "linkedin"]
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "best bluetooth speaker", available, None, "default",
        honor_plan_sources=True,
    )
    pipeline._ensure_unplanned_lanes_in_host_plan(
        plan, available, config=config, requested_sources=requested,
    )
    assert ("linkedin" in plan.subqueries[0].sources) is backfilled


def test_host_plan_backfill_skips_paid_decision_lanes():
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "test topic", ["reddit", "amazon", "meta_ads"], None, "default",
        honor_plan_sources=True,
    )
    pipeline._ensure_unplanned_lanes_in_host_plan(plan, ["reddit", "amazon", "meta_ads"])
    assert plan.subqueries[0].sources == ["reddit"]


def test_host_plan_backfill_says_when_a_paid_lane_is_available_but_not_run(capsys):
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "test topic", ["reddit", "amazon", "meta_ads"], None, "default",
        honor_plan_sources=True,
    )
    pipeline._ensure_unplanned_lanes_in_host_plan(plan, ["reddit", "amazon", "meta_ads"])
    err = capsys.readouterr().err
    assert "[Amazon] available but not requested for this run" in err
    assert "[Meta Ads] available but not requested for this run" in err


@pytest.mark.parametrize("lane", ["amazon", "meta_ads"])
@pytest.mark.parametrize("depth", ["quick", "default"])
def test_host_plan_gains_a_paid_lane_named_in_search(lane, depth, capsys):
    # The runbook has the host request these through --search, not the plan.
    report, fetched = _run_with_plan(
        "test topic", plan_with(["hackernews"]),
        requested_sources=["hackernews", lane], depth=depth,
    )
    assert report.query_plan.subqueries[0].sources == ["hackernews", lane]
    assert lane in fetched
    err = capsys.readouterr().err
    assert f"[Planner] Added" in err and lane in err
    assert "not requested for this run" not in err


@pytest.mark.parametrize(
    "lane,flag", [("amazon", "_amazon_query"), ("meta_ads", "_meta_ads_page")],
)
def test_host_plan_gains_a_paid_lane_whose_targeting_flag_is_set(lane, flag):
    # INCLUDE_SOURCES makes the lane available; the flag is this run's request.
    available = ["reddit", "amazon", "meta_ads"]
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "test topic", available, None, "default",
        honor_plan_sources=True,
    )
    asked = pipeline._paid_lanes_asked_for(None, {flag: "value"})
    assert asked == [lane]
    pipeline._ensure_unplanned_lanes_in_host_plan(plan, available, asked=asked)
    assert plan.subqueries[0].sources == ["reddit", lane]


def test_paid_lane_only_in_include_sources_is_not_asked_for():
    assert pipeline._paid_lanes_asked_for(
        ["reddit"], {"INCLUDE_SOURCES": "amazon,meta_ads"},
    ) == []
    assert pipeline._paid_lanes_asked_for(None, {}) == []


def test_host_plan_naming_a_paid_lane_is_left_alone(capsys):
    report, _ = _run_with_plan(
        "test topic", plan_with(["hackernews"], ["amazon"]),
        requested_sources=["hackernews", "amazon"],
    )
    assert [sq.sources for sq in report.query_plan.subqueries] == [["hackernews"], ["amazon"]]
    assert "[Planner] Added" not in capsys.readouterr().err


def test_amazon_footer_is_silent_when_the_lane_was_available_but_never_ran():
    # It used to print `no products matched "<keyword>"` for a search never made.
    from lib import render

    with patch.object(pipeline, "_paid_lanes_asked_for", return_value=[]):
        report, fetched = _run_with_plan(
            "test topic", plan_with(["hackernews"]),
            requested_sources=["hackernews", "amazon"],
        )
    assert "amazon" not in fetched
    assert "amazon_query" not in report.artifacts
    assert render._amazon_footer_line(report) is None


def test_exclude_sources_keeps_an_installed_lane_out_of_the_backfill():
    def which(name):
        return "/fake/bin/digg-pp-cli" if name == "digg-pp-cli" else None

    with patch.object(pipeline, "which", side_effect=which):
        assert "digg" in pipeline.available_sources({})
        assert "digg" not in pipeline.available_sources({"EXCLUDE_SOURCES": "digg"})


def test_quick_host_plan_keeps_its_source_budget():
    report, fetched = _run_with_plan(
        "test topic", plan_with(["reddit", "youtube"]),
        requested_sources=["reddit", "youtube", "digg", "arxiv"], depth="quick",
    )
    assert [sq.sources for sq in report.query_plan.subqueries] == [["reddit", "youtube"]]
    assert not {"digg", "arxiv"} & fetched


def test_runbook_tells_the_host_to_name_jobs_for_company_topics():
    from tests.skill_contract import reference_text

    runbook = reference_text("research-runbook")
    omit = runbook[runbook.index("Leave out only"):]
    omit = omit[:omit.index(".") + 1]
    assert "`jobs`" not in omit
    assert "`perplexity`" in omit
    assert "For a company or the person who leads it, name `jobs`" in runbook


def test_host_plan_naming_jobs_on_a_person_topic_fetches_jobs():
    report, fetched = _run_with_plan(
        "Jensen Huang", plan_with(["reddit", "jobs"], ["hackernews"]),
    )
    assert _planned(report) == [["reddit", "jobs"], ["hackernews"]]
    assert "jobs" in fetched


# ---- #1449: backfill only lanes that can run this session ----

def _backfill(available, monkeypatch, can_run, **kwargs):
    from lib import trustpilot

    calls = []

    def fake_can_run(config=None):
        calls.append(config)
        return {"can_run": can_run}

    monkeypatch.setattr(trustpilot, "can_run_now", fake_can_run)
    plan = planner._sanitize_plan(
        plan_with(["reddit"]), "test topic", available, None, "default",
        honor_plan_sources=True,
    )
    pipeline._ensure_unplanned_lanes_in_host_plan(plan, available, **kwargs)
    return plan.subqueries[0].sources, calls


def test_trustpilot_without_a_session_is_not_backfilled(monkeypatch, capsys):
    sources, calls = _backfill(["reddit", "trustpilot", "digg"], monkeypatch, can_run=False)
    assert sources == ["reddit", "digg"]
    assert calls
    err = capsys.readouterr().err
    assert "Not adding trustpilot" in err
    assert "Added installed/opted-in/requested sources" in err
    assert "digg" in err and "trustpilot" not in err.split("Added")[1]


def test_trustpilot_that_can_run_is_still_backfilled(monkeypatch):
    sources, _ = _backfill(["reddit", "trustpilot"], monkeypatch, can_run=True)
    assert sources == ["reddit", "trustpilot"]


@pytest.mark.parametrize("kwargs", [
    {"requested_sources": ["reddit", "trustpilot"]},
    {"trustpilot_domain": "example.com"},
])
def test_explicitly_requested_trustpilot_is_backfilled_without_a_session(monkeypatch, kwargs):
    sources, calls = _backfill(["reddit", "trustpilot"], monkeypatch, can_run=False, **kwargs)
    assert sources == ["reddit", "trustpilot"]
    assert calls == []


def test_arxiv_backfill_is_unchanged_and_never_probes_trustpilot(monkeypatch):
    sources, calls = _backfill(["reddit", "arxiv"], monkeypatch, can_run=False)
    assert sources == ["reddit", "arxiv"]
    assert calls == []


def test_runbook_describes_host_plan_backfill_honestly():
    from tests.skill_contract import reference_text

    runbook = reference_text("research-runbook")
    assert "never expands a narrow list" not in runbook
    assert "is added to the primary subquery" in runbook
    assert "`EXCLUDE_SOURCES` or `--search` keeps one out" not in runbook
    assert "exclusions win." in runbook
    assert "plus top-level `jobs_queries`: 2-4 product or team terms" in runbook
    assert "Trustpilot when `trustpilot_can_run` is false" in runbook


def test_search_list_dropping_a_plan_source_warns_once_naming_it(capsys):
    report, fetched = _run_with_plan(
        "test topic", plan_with(["reddit", "tiktok"], ["tiktok"]),
        requested_sources=["reddit", "x"],
    )
    assert [sq.label for sq in report.query_plan.subqueries] == ["part-0"]
    assert "tiktok" not in fetched
    err = capsys.readouterr().err
    warnings = [line for line in err.splitlines() if "--search dropped" in line]
    assert len(warnings) == 1
    assert "tiktok" in warnings[0]
    # The subquery whose only source was tiktok is skipped, and the warning
    # still names tiktok rather than leaving it to the skip line.
    assert "Skipping external-plan subquery part-1" in err


@pytest.mark.parametrize("plan_sources, config", [
    # Not installed: the mock run cannot serve stocktwits.
    (["reddit", "stocktwits"], {}),
    # Engine-attached lanes.
    (["reddit", "amazon"], {}),
    (["reddit", "corpus"], {}),
    (["reddit", "meta_ads"], {}),
    # Excluded by the user, not by --search.
    (["reddit", "tiktok"], {"EXCLUDE_SOURCES": "tiktok"}),
])
def test_sources_search_did_not_drop_never_warn(plan_sources, config, capsys):
    with patch.object(pipeline, "_retrieve_stream", return_value=([], {})):
        pipeline.run(
            topic="test topic", config=config, mock=True, web_backend="none",
            depth="default", requested_sources=["reddit"],
            external_plan=plan_with(plan_sources),
        )
    assert "--search dropped" not in capsys.readouterr().err


def test_unavailable_lanes_do_not_consume_external_plan_slots():
    raw = plan_with(["instagram"], ["pinterest"], ["reddit"], ["hackernews"])
    raw["intent"] = "concept"
    plan = planner._sanitize_plan(
        raw,
        "test topic", ["reddit", "hackernews"], None, "default",
        honor_plan_sources=True,
    )
    assert [(query.label, query.sources) for query in plan.subqueries] == [
        ("part-2", ["reddit"]),
        ("part-3", ["hackernews"]),
    ]


# -- accepted treg key (v5 defaults) ------------------------------------------

TREG_ACCEPTED = {"TREG_API_KEY": "treg-test-token", "TREG_DISCLOSURE": "accepted"}


def _run_accepted(topic, *, plan=None, requested_sources=None, depth="default", config=None):
    # Not mock mode: mock runs treat every source as available.
    with patch.object(pipeline.brightdata, "is_available", return_value=False), \
            patch.object(pipeline, "_retry_thin_sources"), \
            patch.object(pipeline, "_retrieve_stream", return_value=([], {})) as retrieve:
        report = pipeline.run(
            topic=topic, config=dict(config or TREG_ACCEPTED), mock=False, web_backend="none",
            depth=depth, external_plan=plan, requested_sources=requested_sources,
        )
    return report, {call.kwargs["source"] for call in retrieve.call_args_list}


@pytest.mark.parametrize("topic", ["Dana Okafor", "the 2026 election", "Kubernetes operators"])
@pytest.mark.parametrize("depth", ["quick", "default"])
def test_accepted_treg_without_a_plan_never_runs_amazon(topic, depth):
    # The engine planner and fallback plan expand to every available source,
    # so Amazon must not be available without a per-run request.
    report, fetched = _run_accepted(topic, depth=depth)
    assert "amazon" not in fetched
    assert all("amazon" not in sq.sources for sq in report.query_plan.subqueries)
    if depth == "default":  # quick keeps a smaller source budget
        assert "linkedin" in fetched


def test_accepted_treg_shopping_host_plan_with_search_amazon_runs_amazon():
    report, fetched = _run_accepted(
        "best air fryer", plan=plan_with(["reddit"]),
        requested_sources=["reddit", "amazon"],
    )
    assert "amazon" in fetched


def test_accepted_treg_excluded_lanes_are_never_fetched():
    config = {**TREG_ACCEPTED, "EXCLUDE_SOURCES": "linkedin,amazon"}
    _report, fetched = _run_accepted(
        "best air fryer", plan=plan_with(["reddit"]),
        requested_sources=["reddit", "amazon", "linkedin"], config=config,
    )
    assert not {"amazon", "linkedin"} & fetched


def test_runbook_sends_amazon_on_a_person_topic_only_for_an_employer_product():
    from tests.skill_contract import reference_text

    runbook = reference_text("research-runbook")
    step = runbook[runbook.index("### Step 0.5e"):runbook.index("### Step 0.5f")]
    skip = step[step.index("**Skip this step if:**"):]
    assert "the topic is a person with no product on Amazon" in skip.split("\n", 1)[0]
    # The person's name is never the keyword; only the employer's product line.
    assert "never their bare name" in step
    assert '| "Dana Okafor" (nothing on Amazon) | No |' in step
    flag_row = next(line for line in runbook.splitlines() if line.startswith("| `--amazon-query="))
    assert "only for a product they make or sell" in flag_row
    # The host relies on --diagnose, never on reading .env for the disclosure.
    availability = step[step.index("**Availability first.**"):].split("\n", 1)[0]
    assert "amazon_backend" in availability and ".env" not in availability


def test_runbook_names_linkedin_only_for_professional_topics():
    from tests.skill_contract import reference_text

    runbook = reference_text("research-runbook")
    primary = next(line for line in runbook.splitlines() if line.startswith("- **Primary: include every"))
    assert "Name `linkedin` only for professional topics" in primary
