"""Published evidence on GitHub cards must respect the report's UTC cutoff."""

from urllib.parse import parse_qs, urlsplit

import pytest

from lib import github, normalize


START, END = "2024-03-01", "2024-03-31"


def release(tag, published):
    return {"tag_name": tag, "published_at": published}


@pytest.mark.parametrize("older_on_first_page", [False, True], ids=["all-newer", "delayed-publication"])
def test_pinned_project_reads_past_newer_releases_and_keeps_utc_boundaries(monkeypatch, older_on_first_page):
    pages = []

    def fetch(url, *, token=None, timeout, failure_out=None):
        parsed = urlsplit(url)
        params = parse_qs(parsed.query)
        if parsed.path.endswith("/releases"):
            assert token is None
            page = int(params.get("page", ["1"])[0])
            pages.append(page)
            if page == 1:
                size = int(params["per_page"][0])
                rows = [release(f"future-{i}", "2024-04-01T00:00:00Z") for i in range(size)]
                if older_on_first_page:
                    rows[:3] = [release(f"older-{i}", "2024-02-29T00:00:00Z") for i in range(3)]
                return rows
            return [
                release("start", "2024-03-01T00:00:00Z"),
                release("no-date", None),
                {**release("draft", "2024-03-31T23:59:59Z"), "draft": True},
                release("end", "2024-04-01T01:59:59+02:00"),
            ]
        if parsed.path == "/search/issues":
            return {"items": [], "total_count": 0}
        assert parsed.path == "/repos/example/pinned"
        return {"visibility": "public", "created_at": "2024-03-01T00:00:00Z", "stargazers_count": 42}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: "Long current README " * 25)
    [item] = github.search_github_project(["example/pinned"], START, END, token="token")

    assert pages == [1, 2]
    assert item["date"] == END
    assert item["metadata"]["date_is_snapshot"] is False
    assert "Latest release: end (2024-03-31)" in item["snippet"]
    assert "Latest release: start (2024-03-01)" in item["snippet"]
    assert "future-" not in item["snippet"] and "draft" not in item["snippet"]
    assert "at retrieval" in item["snippet"]
    [normalized] = normalize.normalize_source_items("github", [item], START, END)
    assert "Latest release: end (2024-03-31)" in normalized.snippet


@pytest.mark.parametrize("created,expected", [("2024-04-01", 0), ("2024-03-31", 1)])
def test_repository_creation_and_old_context_are_distinct_from_recent_activity(monkeypatch, created, expected):
    enrichment = []

    def fetch(url, *, token=None, timeout, failure_out=None):
        path = urlsplit(url).path
        if path == "/repos/alice/project":
            return {"visibility": "public", "created_at": created + "T00:00:00Z"}
        enrichment.append(path)
        if path.endswith("/releases"):
            return [release("future", "2024-04-01"), release("old", "2024-02-29")]
        return {"items": [], "total_count": 0}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    items = github.search_github_project(["alice/project"], START, END, token="token")
    assert len(items) == expected
    if expected:
        assert items[0]["date"] == END and items[0]["metadata"]["date_is_snapshot"]
        assert "Latest release: old (2024-02-29)" in items[0]["snippet"]
        assert "future" not in items[0]["snippet"]
    else:
        assert enrichment == []


def test_person_counts_and_both_repository_card_types_share_the_cutoff(monkeypatch):
    repos = [
        {"full_name": "alice/future", "created_at": "2024-04-01"},
        {"full_name": "alice/own", "created_at": "2023-01-01"},
    ]
    queries = []

    def fetch(url, *, token=None, timeout, failure_out=None):
        parsed = urlsplit(url)
        query = parse_qs(parsed.query).get("q", [""])[0]
        if parsed.path == "/search/issues":
            queries.append(query)
            if "type:pr" in query:
                hits = [{"html_url": "https://github.com/team/external/pull/1"}] if "is:merged" in query else []
                return {"total_count": 1, "items": hits}
            return {"total_count": 0, "items": []}
        if parsed.path == "/search/repositories":
            assert token == "token"
            assert query == f"is:public user:alice created:<={END}"
            assert parse_qs(parsed.query)["sort"] == ["stars"]
            return {"items": repos}
        if parsed.path.endswith("/releases"):
            return [release("future-version", "2024-04-01"), release("in-window", "2024-03-20")]
        assert parsed.path == "/repos/team/external"
        return {"visibility": "public", "created_at": "2022-12-01"}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    items = github.search_github_person("alice", START, END, token="token")
    by_repo = {item["container"]: item for item in items}
    assert set(by_repo) == {"@alice", "team/external", "alice/own"}
    assert any(f"merged:<={END}" in q for q in queries)
    assert all(f"created:<={END}" in q for q in queries if "is:issue" in q)
    assert "still open at retrieval" in by_repo["@alice"]["snippet"]
    for repo in ("team/external", "alice/own"):
        assert by_repo[repo]["date"] == "2024-03-20"
        assert not by_repo[repo]["metadata"]["date_is_snapshot"]
        assert "future-version" not in by_repo[repo]["snippet"]


def test_live_project_still_fetches_one_small_release_page(monkeypatch):
    queries = []
    pages = []
    _, today = github.dates.get_date_range(0)

    def fetch(url, *, token=None, timeout, failure_out=None):
        parsed = urlsplit(url)
        params = parse_qs(parsed.query)
        if parsed.path.endswith("/releases"):
            pages.append(params)
            return [release("now", today)]
        if parsed.path == "/search/issues":
            queries.append(params["q"][0])
            return {"items": [], "total_count": 0}
        return {"visibility": "public"}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    [item] = github.search_github_project(["owner/name"], today, today, token="token")
    assert pages == [{"per_page": ["3"]}]
    assert all("created:" not in q for q in queries)
    assert "at retrieval" not in item["snippet"]
    assert item["date"] == today and not item["metadata"]["date_is_snapshot"]


def test_live_person_selects_popular_original_projects_before_the_limit(monkeypatch):
    start, today = github.dates.get_date_range(30)

    def fetch(url, *, token=None, timeout, failure_out=None):
        parsed = urlsplit(url)
        if parsed.path == "/search/issues":
            query = parse_qs(parsed.query)["q"][0]
            if "is:merged" in query:
                return {"total_count": 2, "items": [
                    {"html_url": "https://github.com/Alice/small/pull/1"},
                    {"html_url": "https://github.com/team/external/pull/2"},
                ]}
            return {"total_count": 2, "items": []}
        if parsed.path == "/users/alice/repos":
            return [{"full_name": "alice/a-fork", "fork": True}]
        if parsed.path == "/search/repositories":
            params = parse_qs(parsed.query)
            assert params["q"] == ["is:public user:alice"]
            assert params["sort"] == ["stars"] and params["order"] == ["desc"]
            return {"items": [
                {"full_name": "alice/popular", "fork": False, "stargazers_count": 75000},
                {"full_name": "alice/also-popular", "fork": False, "stargazers_count": 3000},
            ]}
        if parsed.path.endswith("/releases"):
            return []
        if parsed.path.startswith("/repos/"):
            return {"visibility": "public"}
        raise AssertionError(parsed.path)

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    monkeypatch.setattr(github, "as_completed", lambda futures: reversed(list(futures)))
    cards = github.search_github_person("alice", start, today, token="token")
    assert "velocity" in cards[0]["metadata"]["labels"]
    own = [item for item in cards if "own-repo" in item["metadata"]["labels"]]
    assert [(x["container"], x["engagement"]["stars"]) for x in own] == [
        ("alice/popular", 75000), ("alice/also-popular", 3000),
    ]
    assert [item["container"] for item in cards if "external-repo" in item["metadata"]["labels"]] == ["team/external"]


def test_busy_repository_historical_lookup_stops_without_dating_a_future_release(monkeypatch):
    pages = []

    def fetch(url, *, token=None, timeout, failure_out=None):
        parsed = urlsplit(url)
        if parsed.path.endswith("/releases"):
            params = parse_qs(parsed.query)
            pages.append(int(params.get("page", ["1"])[0]))
            return [release(f"new-{pages[-1]}-{i}", "2024-04-01") for i in range(int(params["per_page"][0]))]
        if parsed.path == "/search/issues":
            return {"items": [], "total_count": 0}
        return {"visibility": "public"}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    [item] = github.search_github_project(["owner/busy"], START, END, token="token")
    assert pages == [1, 2, 3]
    assert item["metadata"]["date_is_snapshot"]
    assert "No verified release evidence through 2024-03-31" in item["snippet"]
    assert "new-" not in item["snippet"]


def test_push_card_keeps_event_date_and_omits_later_releases(monkeypatch):
    def fetch(url, *, token=None, timeout, failure_out=None):
        path = urlsplit(url).path
        if path.endswith("/events/public"):
            return [{
                "type": "PushEvent", "id": "1", "created_at": "2024-03-18T12:00:00Z",
                "actor": {"login": "alice"}, "repo": {"name": "alice/tool"},
            }]
        if path.endswith("/releases"):
            return [release("future-version", "2024-04-01"), release("in-window", "2024-03-30")]
        if path == "/search/issues":
            return {"items": [], "total_count": 0}
        return {"visibility": "public"}

    monkeypatch.setattr(github, "_fetch_json", fetch)
    monkeypatch.setattr(github, "_fetch_readme_snippet", lambda *a, **kw: None)
    [item] = github.search_github_person("alice", START, END, token="token")
    assert item["date"] == "2024-03-18"
    assert "in-window" in item["snippet"] and "future-version" not in item["snippet"]
    assert "at retrieval" in item["snippet"]


def test_keyword_research_ranks_only_comment_text_available_by_the_cutoff(monkeypatch):
    url = "https://github.com/example/repo/issues/41"
    comments = [
        ("later reply", "2024-04-01T00:00:00Z", "2024-04-01T00:00:00Z", 120),
        ("later edit", "2024-03-02T00:00:00Z", "2024-04-01T00:00:00Z", 110),
        ("undated", None, None, 100),
        ("last second", "2024-04-01T01:59:59+02:00", "2024-03-31T23:59:59Z", 3),
    ]
    def fetch(request_url, *, timeout):
        assert request_url.endswith("/issues/41/comments?per_page=100")
        return [
            {"body": text, "created_at": created, "updated_at": updated, "user": {"login": "alice"},
             "reactions": {"total_count": score}, "html_url": f"{url}#issuecomment-{index}"}
            for index, (text, created, updated, score) in enumerate(comments)
        ]

    monkeypatch.setattr(github, "_fetch_json", fetch)
    [item] = github.enrich_with_comments([{"url": url, "metadata": {}}], "quick", to_date=END)
    assert [(c["excerpt"], c["date"], c["url"]) for c in item["metadata"]["top_comments"]] == [
        ("last second", END, f"{url}#issuecomment-3"),
    ]
