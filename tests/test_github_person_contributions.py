"""Contributor reports distinguish complete PR counts from a page of observed merges."""

from urllib.parse import parse_qs, urlsplit

import pytest

from lib import github


def _prs(repo, start, count):
    return [{"html_url": f"https://github.com/{repo}/pull/{n}"} for n in range(start, start + count)]


def _profile(monkeypatch, pages, *, depth="default", total=250, releases=()):
    requested = []

    def fetch(url, *, token, timeout):
        parsed = urlsplit(url)
        if parsed.path == "/search/repositories":
            return {"items": []}
        assert parsed.path == "/search/issues" and token == "fixture"
        params = parse_qs(parsed.query)
        query = params["q"][0]
        assert "is:public author:alice type:pr created:2026-11-03..2026-12-03" in query
        if "is:merged" in query:
            assert "merged:<=2026-12-03" in query
            page = int(params.get("page", ["1"])[0])
            requested.append(page)
            return pages[page - 1]
        if "is:open" in query:
            return {"total_count": 1}
        return {"total_count": total} if total is not None else None

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_enrich_external_repo", lambda *args: {"releases": list(releases)})
    monkeypatch.setattr(github.dates, "historical_cutoff", lambda date: date)
    items = github.search_github_person("alice", "2026-11-03", "2026-12-03", depth=depth, token="fixture")
    return items[0], {r["container"]: r for r in items[1:]}, requested


def test_deep_report_groups_all_pages_before_choosing_top_repos(monkeypatch):
    pages = [
        {"total_count": 202, "items": _prs("team/first", 1, 100)},
        {"total_count": 202, "items": _prs("team/second", 1, 100)},
        {"total_count": 202, "items": _prs("team/second", 101, 2)},
    ]
    profile, repos, requested = _profile(monkeypatch, pages, depth="deep")
    assert requested == [1, 2, 3]
    assert "202 PRs merged across 2 repos" in profile["title"]
    assert repos["team/second"]["engagement"]["contributed_prs"] == 102
    assert repos["team/first"]["engagement"]["contributed_prs"] == 100


@pytest.mark.parametrize("depth", ["quick", "default"])
def test_one_page_reports_the_scope_of_repo_counts(monkeypatch, depth):
    first = {"total_count": 202, "items": _prs("team/first", 1, 100)}
    profile, repos, requested = _profile(monkeypatch, [first], depth=depth)
    assert requested == [1]
    assert "202 PRs merged" in profile["title"]
    assert "100 sampled across 1 repo" in profile["title"]
    assert repos["team/first"]["engagement"] == {"sampled_contributed_prs": 100}
    assert "100 of 100 sampled merged PRs" in repos["team/first"]["title"]


@pytest.mark.parametrize("last", [None, {"total_count": 101, "items": _prs("team/first", 100, 1)}])
def test_failed_or_overlapping_final_page_cannot_certify_a_repo_total(monkeypatch, last):
    first = {"total_count": 101, "items": _prs("team/first", 1, 100)}
    profile, repos, requested = _profile(monkeypatch, [first, last], depth="deep")
    assert requested == [1, 2]
    assert "100 sampled across 1 repo" in profile["title"]
    assert repos["team/first"]["engagement"] == {"sampled_contributed_prs": 100}


@pytest.mark.parametrize("response", [None, {"total_count": 0, "incomplete_results": True, "items": []}])
def test_unavailable_merge_count_is_not_a_zero_percent_merge_rate(monkeypatch, response):
    profile, _, _ = _profile(monkeypatch, [response], total=9)
    assert profile["engagement"] == {"total_prs": 9}
    assert "9 total PRs submitted" in profile["title"]
    assert "merge rate" not in profile["snippet"]


def test_missing_submission_total_preserves_verified_merges_without_a_rate(monkeypatch):
    merged = {"total_count": 1, "items": _prs("team/proj", 1, 1)}
    profile, repos, _ = _profile(monkeypatch, [merged], total=None)
    assert profile["engagement"] == {"merged_prs": 1}
    assert "merge rate" not in profile["snippet"]
    assert repos["team/proj"]["engagement"]["contributed_prs"] == 1


def test_deep_report_observes_the_github_search_limit(monkeypatch):
    pages = [{"total_count": 1200, "items": _prs("team/proj", n * 100 + 1, 100)} for n in range(10)]
    profile, repos, requested = _profile(monkeypatch, pages, depth="deep", total=1300)
    assert requested == list(range(1, 11))
    assert "1200 PRs merged" in profile["title"] and "1000 sampled" in profile["title"]
    assert repos["team/proj"]["engagement"] == {"sampled_contributed_prs": 1000}


def test_incomplete_search_keeps_identified_prs_as_a_sample(monkeypatch):
    partial = {"total_count": 40, "incomplete_results": True, "items": _prs("team/proj", 1, 3)}
    profile, repos, requested = _profile(monkeypatch, [partial], depth="deep")
    assert requested == [1]
    assert "Sampled 3 merged PRs across 1 repo" in profile["title"]
    assert profile["engagement"] == {"total_prs": 250}
    assert repos["team/proj"]["engagement"] == {"sampled_contributed_prs": 3}


def test_a_repository_url_without_a_pr_cannot_complete_the_breakdown(monkeypatch):
    page = {"total_count": 2, "items": [*_prs("team/proj", 1, 1), {"html_url": "https://github.com/team/proj"}]}
    profile, repos, _ = _profile(monkeypatch, [page])
    assert "1 sampled across 1 repo" in profile["title"]
    assert repos["team/proj"]["engagement"] == {"sampled_contributed_prs": 1}


def test_external_card_cites_the_contributors_observed_merge_across_pages(monkeypatch):
    first = _prs("team/proj", 1, 100)
    first[0].update(title="Earlier change", pull_request={"merged_at": "2026-11-08T09:00:00Z"})
    last = _prs("team/proj", 101, 1)
    last[0].update(title="Align the warmup steps", pull_request={"merged_at": "2026-11-26T08:55:11Z"})
    pages = [{"total_count": 101, "items": rows} for rows in (first, last)]
    releases = [{"name": "project release", "date": "2026-12-01", "body": ""}]
    for depth, day, example, count_key in (
        ("default", "2026-11-08", first[0], "sampled_contributed_prs"),
        ("deep", "2026-11-26", last[0], "contributed_prs"),
    ):
        _, repos, _ = _profile(monkeypatch, pages, depth=depth, releases=releases)
        card = repos["team/proj"]
        assert card["date"] == day and not card["metadata"]["date_is_snapshot"]
        assert card["engagement"][count_key] == (100 if depth == "default" else 101)
        assert example["html_url"] in card["snippet"] and example["title"] in card["snippet"]
        assert "project release (2026-12-01)" in card["snippet"]


def test_closed_at_does_not_date_a_contribution_without_a_merge_timestamp(monkeypatch):
    rows = _prs("team/proj", 1, 1)
    rows[0].update(closed_at="2026-11-30T23:59:00Z", pull_request={"merged_at": None})
    _, repos, _ = _profile(monkeypatch, [{"total_count": 1, "items": rows}])
    card = repos["team/proj"]
    assert card["date"] == "2026-12-03" and card["metadata"]["date_is_snapshot"]
    assert rows[0]["html_url"] not in card["snippet"]


def test_only_an_in_window_timestamp_can_date_the_cited_pr(monkeypatch):
    rows = _prs("team/proj", 1, 3)
    for row, day in zip(rows, ("2026-11-02", "2026-11-03", "2026-12-04")):
        row.update(pull_request={"merged_at": day + "T00:00:00Z"})
    _, repos, _ = _profile(monkeypatch, [{"total_count": 3, "items": rows}])
    card = repos["team/proj"]
    assert card["date"] == "2026-11-03"
    assert rows[1]["html_url"] in card["snippet"]
    assert rows[0]["html_url"] not in card["snippet"] and rows[2]["html_url"] not in card["snippet"]


def test_paging_deadline_preserves_the_first_page(monkeypatch):
    monkeypatch.setattr(github.time, "monotonic", lambda: 121.0)
    monkeypatch.setattr(github, "_fetch_json", lambda *args, **kwargs: pytest.fail("expired page request"))
    first = {"total_count": 150, "items": _prs("team/proj", 1, 100)}
    repos, complete = github._person_merged_repos(
        github.SEARCH_URL, first, "fixture", 10, from_date="2026-11-03", to_date="2026-12-03", deadline=120,
    )
    assert {repo: group.count for repo, group in repos.items()} == {"team/proj": 100}
    assert not complete
