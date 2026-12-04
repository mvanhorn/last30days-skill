"""Contributor reports distinguish complete PR counts from a page of observed merges."""

from urllib.parse import parse_qs, urlsplit

import pytest

from lib import github


def _prs(repo, start, count):
    return [{"html_url": f"https://github.com/{repo}/pull/{n}"} for n in range(start, start + count)]


def _profile(monkeypatch, pages, *, depth="default", total=250):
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
    monkeypatch.setattr(github, "_enrich_external_repo", lambda *args: {})
    monkeypatch.setattr(github, "_historical_cutoff", lambda date: date)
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


def test_paging_deadline_preserves_the_first_page(monkeypatch):
    monkeypatch.setattr(github.time, "monotonic", lambda: 121.0)
    monkeypatch.setattr(github, "_fetch_json", lambda *args, **kwargs: pytest.fail("expired page request"))
    first = {"total_count": 150, "items": _prs("team/proj", 1, 100)}
    counts, complete = github._person_merged_repos(github.SEARCH_URL, first, "fixture", 10, deadline=120)
    assert counts == {"team/proj": 100}
    assert not complete
