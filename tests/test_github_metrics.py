"""GitHub repo/profile counters keep their own units instead of posing as comments."""

import io
import urllib.parse
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lib import dedupe, fusion, github, normalize, render, schema, signals

START, END = "2026-10-01", "2026-10-25"


def _fake_json(url, **kwargs):
    parsed = urllib.parse.urlsplit(url)
    if "/events/public" in parsed.path:
        return [{
            "id": "event-1", "type": "PushEvent", "actor": {"login": "alice"},
            "repo": {"name": "alice/own"}, "created_at": "2026-10-20T12:00:00Z",
        }]
    if parsed.path == "/search/repositories":
        return {"items": [{
            "full_name": "alice/own", "stargazers_count": 123,
            "open_issues_count": 17, "description": "Own repo", "fork": False,
        }]}
    if parsed.path == "/search/issues":
        query = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
        if "author:alice" in query:
            merged = "is:merged" in query
            return {
                "total_count": 3 if merged else 8,
                "items": [
                    {"html_url": "https://github.com/other/ext/pull/1"},
                    {"html_url": "https://github.com/alice/own/pull/2"},
                    {"html_url": "https://github.com/alice/own/pull/3"},
                ] if merged else [],
            }
        return {"total_count": 1, "items": [{
            "title": "Real issue", "comments": 9, "reactions": {"total_count": 5},
            "html_url": "https://github.com/alice/own/issues/1",
        }]}
    if parsed.path.endswith("/releases"):
        return []
    if parsed.path.startswith("/repos/"):
        return {
            "stargazers_count": 123, "open_issues_count": 17, "visibility": "public",
            "description": "Repo description", "language": "Python", "forks_count": 4,
        }
    raise AssertionError(f"Unexpected HTTP endpoint: {url}")


@pytest.fixture(autouse=True)
def _offline_github(monkeypatch):
    monkeypatch.setattr(github, "_fetch_json", _fake_json)
    monkeypatch.setattr(github.http, "open_request", lambda *a, **kw: io.BytesIO(b"README"))


def _person_item(label):
    items = github.search_github_person("alice", START, END, token="dummy-token")
    return next(x for x in items if label in x["metadata"]["labels"])


@pytest.mark.parametrize(
    "collect, key, count",
    [
        (lambda: github._person_recent_pushes(
            "alice", START, END, github.PERSON_DEPTH_LIMITS["default"], "dummy-token")[0],
         "open_issues", 17),
        (lambda: _person_item("own-repo"), "open_issues", 17),
        (lambda: _person_item("external-repo"), "contributed_prs", 1),
        (lambda: _person_item("velocity"), "total_prs", 8),
        (lambda: github.search_github_project(["alice/own"], START, END, token="dummy-token")[0],
         "open_issues", 17),
    ],
    ids=["recent-push", "own-repo", "external-repo", "velocity", "project"],
)
def test_collector_counters_are_not_comments(collect, key, count):
    observed = "2026-11-03"
    received = datetime(2026, 11, 3, 9, 21, 5, tzinfo=timezone.utc)
    with patch.object(github, "datetime", wraps=datetime) as clock, patch.object(
        github.dates, "get_date_range", return_value=(observed, observed)
    ):
        clock.now.return_value = received
        item = collect()
    assert item["engagement"][key] == count
    assert "comments" not in item["engagement"]
    assert item["metadata"].get("comment_count", 0) == 0
    card = normalize._normalize_github("github", item, 0, START, END)
    assert card.engagement[key] == count
    if "stars" in card.engagement:
        assert item["metadata"]["repo_counts_observed_at"] == received.isoformat()
        assert card.metadata["repo_counts_observed_at"] == received.isoformat()
        assert f"Repository counts observed {observed} UTC" in card.snippet
    else:
        assert "repo_counts_observed_at" not in card.metadata


def test_project_description_survives_normalization_for_local_ranking():
    [raw] = github.search_github_project(["alice/own"], START, END, token="dummy-token")
    card = normalize._normalize_github("github", raw, 0, START, END)
    assert card.metadata["repo_description"] == "Repo description"


def test_one_issue_leading_both_searches_appears_once_on_both_cards():
    [project] = github.search_github_project(["alice/own"], START, END, token="dummy-token")
    for item in (project, _person_item("own-repo")):
        assert item["snippet"].count("Real issue") == 1
        assert 'Open issue (enhancement, by reactions): "Real issue" (5 reactions, 9 comments)' in item["snippet"]


def test_unlabelled_open_issues_are_described_by_their_actual_sort(monkeypatch):
    def fetch(url, **kwargs):
        data = _fake_json(url, **kwargs)
        if "/search/issues" in url:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "label:enhancement" in query["q"][0]:
                return {"total_count": 0, "items": []}
            if query["sort"] == ["comments"]:
                data["items"][0].update(html_url="https://github.com/alice/own/issues/2", title="Release plans")
        return data

    monkeypatch.setattr(github, "_fetch_json", fetch)
    [item] = github.search_github_project(["alice/own"], START, END, token="dummy-token")
    assert 'Open issue (by reactions): "Real issue"' in item["snippet"]
    assert 'Open issue (by comments): "Release plans"' in item["snippet"]


@pytest.mark.parametrize("mode", ["project", "own-repo", "recent-push"])
def test_repo_cards_label_the_combined_open_issue_and_pr_count(mode):
    if mode == "project":
        [item] = github.search_github_project(["alice/own"], START, END, token="dummy-token")
    elif mode == "recent-push":
        [item] = github._person_recent_pushes(
            "alice", START, END, github.PERSON_DEPTH_LIMITS["default"], "dummy-token",
        )
    else:
        item = _person_item("own-repo")
    assert "17 open issues/PRs" in item["snippet"]
    if mode != "recent-push":
        assert "17 open issues/PRs" in item["title"]


@pytest.mark.parametrize("fields, expected", [
    ({}, {}),
    ({"stargazers_count": 0, "open_issues_count": 0}, {"stars": 0, "open_issues": 0}),
    ({"stargazers_count": None, "open_issues_count": 7}, {"open_issues": 7}),
    ({"stargazers_count": 3, "open_issues_count": False}, {"stars": 3}),
    ({"stargazers_count": -1, "open_issues_count": "5"}, {}),
])
def test_repository_cards_publish_only_measured_counters(monkeypatch, fields, expected):
    def fetch(url, **kwargs):
        data = _fake_json(url, **kwargs)
        path = urllib.parse.urlsplit(url).path
        if path == "/search/repositories":
            return {"items": [{"full_name": "alice/own", **fields}]}
        if path in ("/repos/alice/own", "/repos/other/ext"):
            return {"visibility": "public", **fields}
        return data

    monkeypatch.setattr(github, "_fetch_json", fetch)
    [project] = github.search_github_project(["alice/own"], START, END, token="dummy-token")
    [pushed] = github._person_recent_pushes("alice", START, END, github.PERSON_DEPTH_LIMITS["quick"], "dummy-token")
    cards = github.search_github_person("alice", START, END, token="dummy-token")
    for raw in [project, pushed, *(card for card in cards if "velocity" not in card["metadata"]["labels"])]:
        external = "external-repo" in raw["metadata"]["labels"]
        counters = dict(expected)
        if external:
            counters.pop("open_issues", None)
        card = normalize._normalize_github("github", raw, 0, START, END)
        assert card.engagement == {**counters, **({"contributed_prs": 1} if external else {})}
        assert signals.is_repo_snapshot(card) and signals.engagement_score(card) is None
        assert bool(card.metadata.get("repo_counts_observed_at")) == bool(counters)
        assert ("Repository counts observed" in card.snippet) == bool(counters)
        assert (f"{counters['stars']} stars" if "stars" in counters else "stars unavailable") in card.snippet
        if not external:
            assert (f"{counters['open_issues']} open issues/PRs" if "open_issues" in counters
                    else "open issue/PR count unavailable") in card.snippet
        if "stars" not in counters:
            assert raw.get("score") is None and raw["metadata"].get("reactions") is None
            assert "0 stars" not in card.body + card.why_relevant
    assert project["metadata"].get("github_stars", {}) == (
        {"alice/own": expected["stars"]} if "stars" in expected else {}
    )


def test_missing_repository_response_preserves_public_activity(monkeypatch):
    def fetch(url, **kwargs):
        path = urllib.parse.urlsplit(url).path
        if path in ("/repos/alice/own", "/repos/other/ext"):
            return None
        return _fake_json(url, **kwargs)

    monkeypatch.setattr(github, "_fetch_json", fetch)
    contributed = _person_item("external-repo")
    assert contributed["engagement"] == {"contributed_prs": 1}
    assert contributed["container"] == "other/ext" and "stars unavailable" in contributed["snippet"]

    def empty_pr_search(url, **kwargs):
        if "/search/issues?" in url:
            return {"items": [], "total_count": 0}
        return fetch(url, **kwargs)

    monkeypatch.setattr(github, "_fetch_json", empty_pr_search)
    [raw] = github.search_github_person("alice", START, END, token="dummy-token")
    [event] = normalize.normalize_source_items("github", [raw], START, END)
    assert event.engagement == {}
    assert event.published_at == "2026-10-20" and "@alice pushed alice/own" in event.title
    assert "repo_counts_observed_at" not in event.metadata and "0 stars" not in event.body


@pytest.mark.parametrize("value, measured", [(None, False), (False, False), (-1, False), (0, True)])
def test_missing_stars_cannot_become_a_verified_or_replayed_claim(monkeypatch, value, measured):
    response = {"visibility": "public", "stargazers_count": value}
    monkeypatch.setattr(github, "_fetch_json", lambda *args, **kw: response)
    monkeypatch.setattr(github.http, "request", lambda *args, **kw: response)
    monkeypatch.setattr(github, "_resolve_token", lambda *args: "dummy-token")
    candidate = SimpleNamespace(url="https://github.com/alice/own", title="Repo", evidence="Public project", metadata={})
    recorded = {}
    assert github.enrich_candidates_with_stars([candidate], collect_map=recorded) == int(measured)
    assert recorded == ({"alice/own": 0} if measured else {})
    assert github.apply_star_map([candidate], {"alice/own": value}) == int(measured)
    assert ("live: 0 stars" in candidate.evidence) == measured
    if measured:
        assert github.refetch_datum(None, "alice/own")["value"] == 0
    else:
        with pytest.raises(KeyError):
            github.refetch_datum(None, "alice/own")


def _item(item_id, engagement, url="https://github.com/alice/own"):
    return schema.SourceItem(
        item_id=item_id, source="github", title="t", body="", url=url, engagement=engagement,
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("include_issues", [True, False])
def test_repeated_repo_keeps_one_observation_and_independent_activity(reverse, include_issues):
    older = _item("older", {"stars": 120, "open_issues": 5, "contributed_prs": 4})
    older.metadata = {"repo_counts_observed_at": "2026-11-04T08:30:00Z", "date_is_snapshot": True,
                      "top_comments": [{"excerpt": "A previous comment"}]}
    older.title = older.snippet = older.body = "Earlier measurement: 120 stars and five open issues and PRs"
    older.published_at = "2026-10-02"
    newer = _item("newer", {"stars": 100}, url="https://github.com/alice/own/")
    if include_issues:
        newer.engagement["open_issues"] = 17
    newer.title = newer.snippet = newer.body = "Later measurement: 100 stars"
    newer.published_at = "2026-10-25"
    newer.metadata = {"repo_counts_observed_at": "2026-11-04T09:30:00Z", "date_is_snapshot": False}

    [merged] = dedupe.dedupe_items([newer, older] if reverse else [older, newer])
    assert merged.engagement == {**newer.engagement, "contributed_prs": 4}
    assert merged.metadata["repo_counts_observed_at"] == newer.metadata["repo_counts_observed_at"]
    assert (merged.title, merged.body, merged.snippet) == (newer.title, newer.body, newer.snippet)
    assert merged.published_at == newer.published_at and not merged.metadata["date_is_snapshot"]
    assert merged.metadata["top_comments"] == older.metadata["top_comments"]
    assert older.engagement["stars"] == 120 and "top_comments" not in newer.metadata

    plan = schema.QueryPlan(
        raw_topic="repo", intent="general", freshness_mode="balanced_recent", cluster_mode="story",
        subqueries=[schema.SubQuery(label=label, search_query="repo", ranking_query="repo", sources=["github"])
                    for label in ("a", "b")], source_weights={"github": 1.0},
    )
    rows = [newer, older] if reverse else [older, newer]
    [candidate] = fusion.weighted_rrf({("a", "github"): rows[:1], ("b", "github"): rows[1:]}, plan, pool_limit=2)
    assert (candidate.title, candidate.snippet) == (newer.title, newer.snippet)
    assert schema.candidate_primary_item(candidate).engagement == merged.engagement


def test_day_only_and_legacy_repository_snapshots_remain_coherent():
    legacy = _item("legacy", {"stars": 10, "open_issues": 8})
    dated = _item("dated", {"stars": 0, "open_issues": 0})
    dated.metadata = {"repo_counts_observed_on": "2026-11-03"}
    for pair in ([legacy, dated], [dated, legacy]):
        [merged] = dedupe.dedupe_items(pair)
        assert merged.engagement == dated.engagement and merged.metadata == dated.metadata
    dated.metadata.clear()
    [merged] = dedupe.dedupe_items([dated, legacy])
    assert merged.engagement == dated.engagement and not merged.metadata


def test_failed_enrichment_of_same_push_does_not_replace_measured_copy():
    missing = _item("unmeasured", {})
    observed = _item("measured", {"stars": 0, "open_issues": 0})
    for item in (missing, observed):
        item.metadata = {"labels": ["person-profile", "recent-push"]}
        item.published_at = END
    missing.body = missing.snippet = "Push with a long description and stars unavailable"
    observed.body = observed.snippet = "Push with 0 stars"
    observed.metadata["repo_counts_observed_at"] = "2026-10-25T18:00:00Z"
    for pair in ([missing, observed], [observed, missing]):
        [merged] = dedupe.dedupe_items(pair)
        assert (merged.engagement, merged.metadata, merged.snippet) == (
            observed.engagement, observed.metadata, observed.snippet,
        )


def test_old_repository_counts_cannot_subtract_from_other_cards():
    good = _item("one", {"stars": 2, "open_issues": 7})
    bad = _item("two", {"stars": 2, "open_issues": -3}, "https://github.com/other/two")
    for item in (good, bad):
        item.metadata["labels"] = ["project-mode"]
    payload = {
        "topic": "projects", "range_from": START, "range_to": END, "generated_at": END,
        "provider_runtime": {"reasoning_provider": "local", "planner_model": "fixture", "rerank_model": "fixture"},
        "query_plan": {"intent": "product", "freshness_mode": "balanced_recent", "cluster_mode": "none", "raw_topic": "projects"},
        "items_by_source": {"github": [schema.to_dict(good), schema.to_dict(bad)]},
    }
    report = schema.report_from_dict(payload)
    [one, two] = report.items_by_source["github"]
    assert one.engagement == good.engagement and two.engagement == {"stars": 2}
    assert payload["items_by_source"]["github"][1]["engagement"]["open_issues"] == -3
    [line] = render._build_source_footer_lines(report)
    assert "7 open issues/PRs" in line and "open issues/PRs measured on 1 of 2 repository cards" in line
    assert render._aggregate_engagement("github", [one, two]) == "4stars, 7open"


@pytest.mark.parametrize("invalid", [False, -1, 1.25, "NaN", "missing"])
def test_old_invalid_star_enrichments_preserve_measured_siblings(invalid):
    payload = {"candidate_id": "C1", "item_id": "G1", "source": "reddit", "title": "Projects",
               "metadata": {"github_stars": {"a/b": invalid, "c/d": 0, "e/f": 27}}}
    cached = schema.candidate_from_dict(payload)
    assert cached.metadata["github_stars"] == {"c/d": 0, "e/f": 27}
    assert "a/b" in payload["metadata"]["github_stars"]
    item = schema.to_dict(_item("G1", {"stars": invalid, "contributed_prs": 1}))
    item["metadata"] = {"repo_counts_observed_on": END}
    restored = schema.source_item_from_dict(item)
    assert restored.engagement == {"contributed_prs": 1} and not schema.github_repo_count_time(restored)


def test_loading_older_whole_count_encodings_keeps_their_evidence():
    raw = schema.to_dict(_item("G1", {"stars": "7.00", "open_issues": 0.0}))
    raw["metadata"] = {"repo_counts_observed_on": END}
    item = schema.source_item_from_dict(raw)
    assert item.engagement == raw["engagement"] and schema.github_repo_count_time(item)
    raw.update(source="reddit", engagement={"score": -3})
    assert schema.source_item_from_dict(raw).engagement == {"score": -3}


def test_public_snippet_link_gets_the_same_stars_live_and_on_replay():
    payload = {
        "candidate_id": "C1", "item_id": "W1", "source": "web", "title": "Release notes",
        "url": "https://example.org/post",
        "snippet": "See [the release](https://github.com/Example/Tool/releases/tag/v2).",
    }
    live = schema.candidate_from_dict(payload)
    replay = schema.candidate_from_dict(payload)
    snapshots = {}
    assert github.enrich_candidates_with_stars([live], token="dummy-token", collect_snapshots=snapshots) == 1
    assert live.metadata["github_stars"] == {"Example/Tool": 123}
    assert github.apply_star_map([replay], snapshots) == 1
    assert replay.metadata == live.metadata
    assert live.snippet == replay.snippet == payload["snippet"]


def test_non_repository_links_do_not_take_the_lookup_budget_or_get_replayed_stars():
    other = SimpleNamespace(
        url="https://docs.github.com/en/actions",
        title="See github.com/trending/python",
        evidence="https://notgithub.com/Example/Tool",
        metadata={},
    )
    repo = SimpleNamespace(url="https://WWW.GitHub.com/Example/Tool.git", metadata={})
    with patch.object(github, "_fetch_repo_info", return_value={"stars": 42}) as fetch:
        assert github.enrich_candidates_with_stars([other, repo], token="dummy-token", max_repos=1) == 1
        fetch.assert_called_once_with("Example/Tool", "dummy-token")
    assert repo.metadata["github_stars"] == {"Example/Tool": 42}
    assert github.apply_star_map([other], {"en/actions": 1, "trending/python": 2, "example/tool": 42}) == 0
    assert other.metadata == {}


def test_star_lookup_prefers_the_linked_repo_over_others_mentioned_in_text():
    candidate = SimpleNamespace(
        url="https://github.com/Example/Tool/issues/1",
        title="Compare github.com/example/tool with github.com/other/lib",
        snippet="See github.com/other/lib.git.",
        evidence="Also github.com/third/project",
        metadata={},
    )
    assert github.extract_repo_refs([candidate]) == ["Example/Tool", "other/lib", "third/project"]
    assert github.apply_star_map([candidate], {"other/lib": 7, "example/tool": 42}) == 1
    assert candidate.metadata["github_stars"] == {"Example/Tool": 42}


def test_direct_repo_urls_get_the_lookup_budget_before_snippet_links():
    article = SimpleNamespace(
        url="https://example.org/comparison",
        snippet=" ".join(f"https://github.com/sample/repo{i}" for i in range(10)),
        metadata={},
    )
    repo = SimpleNamespace(url="https://github.com/direct/project", metadata={})

    with patch.object(github, "_fetch_repo_info", return_value={"stars": 42}) as fetch:
        assert github.enrich_candidates_with_stars([article, repo], token="dummy-token") == 2

    assert fetch.call_count == 10
    assert repo.metadata["github_stars"] == {"direct/project": 42}
    assert article.metadata["github_stars"] == {"sample/repo0": 42}
    called_repos = {call.args[0] for call in fetch.call_args_list}
    assert called_repos == {"direct/project", *(f"sample/repo{i}" for i in range(9))}


def test_redirect_urls_remain_secondary_to_a_direct_github_candidate():
    redirects = [
        SimpleNamespace(
            url=f"https://example.org/redirect?target=https://github.com/sample/repo{i}",
            metadata={},
        )
        for i in range(10)
    ]
    direct = SimpleNamespace(
        url="https://WWW.GitHub.com/Direct/Project/issues/3",
        metadata={},
    )

    with patch.object(github, "_fetch_repo_info", return_value={"stars": 42}) as fetch:
        assert github.enrich_candidates_with_stars(
            [*redirects, direct], token="dummy-token",
        ) == 10

    assert {call.args[0] for call in fetch.call_args_list} == {
        "Direct/Project", *(f"sample/repo{i}" for i in range(9)),
    }
    assert direct.metadata["github_stars"] == {"Direct/Project": 42}
    assert redirects[0].metadata["github_stars"] == {"sample/repo0": 42}
    assert redirects[-1].metadata == {}


def test_star_lookups_skip_candidates_with_local_corpus_text():
    candidate = schema.candidate_from_dict({
        "candidate_id": "C1", "item_id": "W1", "source": "web", "sources": ["web", "corpus"],
        "title": "Notes", "snippet": "See github.com/example/tool",
    })
    assert github.extract_repo_refs([candidate]) == []
    assert github.apply_star_map([candidate], {"example/tool": 123}) == 0
    assert candidate.metadata == {}


def test_recorded_star_enrichment_accepts_saved_count_encodings_without_loosening_live_reads(monkeypatch):
    candidate = SimpleNamespace(url="https://github.com/example/tool", title="Tool", metadata={})
    stamp = "2026-11-22T12:00:00Z"
    assert github.apply_star_map([candidate], {"example/tool": {"stars": "7.00", "observed_at": stamp}}) == 1
    assert candidate.metadata["github_stars"]["example/tool"] == 7
    assert candidate.metadata["github_stars_observed_at"]["example/tool"] == stamp
    assert github.apply_star_map([candidate], {"example/tool": "0.0"}) == 1
    assert candidate.metadata["github_stars"]["example/tool"] == 0
    assert "example/tool" not in candidate.metadata["github_stars_observed_at"]

    raw = {"visibility": "public", "stargazers_count": "7.00"}
    assert "stars" not in github._repo_metadata(raw, stamp)
    monkeypatch.setattr(github, "_resolve_token", lambda: None)
    monkeypatch.setattr(github.http, "request", lambda *args, **kwargs: raw)
    with pytest.raises(KeyError):
        github.refetch_datum(None, "example/tool")


def test_footer_labels_each_counter_and_keeps_real_comments():
    report = schema.Report(
        topic="t", range_from=START, range_to=END, generated_at=f"{END}T12:00:00Z",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="gemini", planner_model="m", rerank_model="m",
        ),
        query_plan=schema.QueryPlan(
            intent="general", freshness_mode="balanced_recent", cluster_mode="story",
            raw_topic="t", subqueries=[], source_weights={"github": 1.0},
        ),
        clusters=[], ranked_candidates=[], errors_by_source={},
        items_by_source={"github": [
            _item("repo", {"stars": 1200, "open_issues": 17}),
            _item("profile", {"merged_prs": 3, "total_prs": 8}, "https://github.com/alice"),
            _item("ext", {"stars": 5, "contributed_prs": 2}, "https://github.com/other/ext"),
            _item("issue", {"comments": 9, "reactions": 4}, "https://github.com/alice/own/issues/1"),
        ]},
    )
    assert render._build_source_footer_lines(report) == [
        "🐙 GitHub: 4 items │ 1,205 stars │ 3 merged │ 4 reactions │ 17 open issues/PRs"
        " │ 8 total PRs │ 2 contributed PRs │ 9 comments"
    ]


def test_aggregate_stats_tell_total_and_contributed_prs_apart():
    items = [
        _item("profile", {"merged_prs": 3, "total_prs": 8}, "https://github.com/alice"),
        _item("ext", {"stars": 5, "contributed_prs": 2}, "https://github.com/other/ext"),
    ]
    assert render._aggregate_engagement("github", items) == "5stars, 3merged, 8PRs, 2contrib"


@pytest.mark.parametrize("n,expected", [(999_499, "999K"), (999_500, "1.0M"), (999_999, "1.0M"), (1_000_000, "1.0M")])
def test_format_stars_rolls_over_to_millions_at_the_rounding_boundary(n, expected):
    assert github._format_stars(n) == expected
