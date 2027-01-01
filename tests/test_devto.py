"""dev.to source: tag and search retrieval, relevance gating, comments."""

import datetime
import time
import urllib.parse

import pytest

from lib import devto, fetch_memo, normalize, pipeline


TODAY = datetime.date(2026, 10, 11)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr(devto, "_today", lambda: TODAY)


def _article(article_id, title, *, tags=("ai",), published="2026-10-05T12:00:00Z", reactions=5, comments=2):
    return {
        "id": article_id,
        "title": title,
        "description": f"About {title}",
        "url": f"https://dev.to/someone/post-{article_id}",
        "published_at": published,
        "public_reactions_count": reactions,
        "comments_count": comments,
        "reading_time_minutes": 4,
        "tag_list": list(tags),
        "user": {"username": f"user{article_id}", "name": "Someone"},
        "ai_disclosure_level": "not_disclosed",
    }


class FakeApi:
    def __init__(self, tags=None, search=None, comments=None, fail=()):
        self.tags = tags or {}
        self.search = search or []
        self.comments = comments or {}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, method, url, headers=None, **kwargs):
        self.calls.append(url)
        parsed = urllib.parse.urlparse(url)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        if parsed.path == "/api/articles":
            if "tag" in self.fail:
                raise OSError("tag feed down")
            return self.tags.get(query["tag"], [])
        if parsed.path == "/api/articles/search":
            if "search" in self.fail:
                raise OSError("search down")
            assert headers and headers.get("Accept") == "application/vnd.forem.api-v1+json"
            return self.search
        if parsed.path == "/api/comments":
            return self.comments.get(query["a_id"], [])
        raise AssertionError(f"unexpected URL {url}")


def _install(monkeypatch, api):
    monkeypatch.setattr(devto.http, "request", api)
    return api


def test_devto_is_off_by_default():
    assert "devto" not in pipeline.available_sources({}, None, x_pending=False)


def test_devto_tags_include_sources_and_search_each_activate_it():
    assert "devto" in pipeline.available_sources({"_devto_tags": ["rust"]}, None, x_pending=False)
    assert "devto" in pipeline.available_sources({"INCLUDE_SOURCES": "devto"}, None, x_pending=False)
    assert "devto" in pipeline.available_sources({}, ["devto"], x_pending=False)


def test_search_alias_maps_dev_to():
    assert pipeline.normalize_requested_sources(["dev.to"]) == ["devto"]


def test_resolve_tags_normalizes_dedupes_and_caps_by_depth():
    assert devto.resolve_tags(None) == []
    assert devto.resolve_tags(["#Rust", "async", "rust", "web dev"], depth="deep") == ["rust", "async", "webdev"]
    assert devto.resolve_tags(["a", "b", "c"], depth="quick") == ["a"]


def test_without_tags_only_search_runs(monkeypatch):
    api = _install(monkeypatch, FakeApi())
    devto.search_devto("Claude Code", "2026-09-11", "2026-10-11")
    assert not any("tag=" in url for url in api.calls)
    assert sum("/search" in url for url in api.calls) == 1


def test_tag_feed_and_search_merge_dedupe_and_filter(monkeypatch):
    shared = _article(1, "Kubernetes autoscaling in practice", tags=("kubernetes",))
    api = _install(monkeypatch, FakeApi(
        tags={"kubernetes": [shared, _article(2, "Kubernetes operators", tags=("kubernetes",))]},
        search=[
            dict(shared),
            _article(3, "Debugging Kubernetes pods", tags=("kubernetes", "devops")),
            _article(4, "My favourite sourdough recipe", tags=("cooking",)),
        ],
    ))
    result = devto.search_devto("kubernetes", "2026-09-11", "2026-10-11", tags=["kubernetes"])
    ids = sorted(article["id"] for article in result["articles"])
    assert ids == [1, 2, 3]
    assert "error" not in result
    tag_call = next(url for url in api.calls if "tag=" in url)
    assert "top=31" in tag_call


def test_articles_outside_the_window_are_dropped(monkeypatch):
    _install(monkeypatch, FakeApi(tags={"rust": [
        _article(1, "Rust async", tags=("rust",), published="2026-10-01T00:00:00Z"),
        _article(2, "Rust async old", tags=("rust",), published="2026-08-01T00:00:00Z"),
    ]}))
    result = devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"], search_query="")
    assert [article["id"] for article in result["articles"]] == [1]


@pytest.mark.parametrize("tags", [None, ["rust"]])
def test_historical_window_reaches_back_from_today_and_keeps_upper_bound(monkeypatch, tags):
    historical = _article(1, "Rust async", tags=("rust",), published="2026-08-10T12:00:00Z")
    recent = _article(2, "Rust async current", tags=("rust",), published="2026-10-10T12:00:00Z")
    calls = []

    def relative_window_api(method, url, headers=None, **kwargs):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        days = int(query["top"])
        calls.append(days)
        assert (query["per_page"], query["page"]) == ("1000", "1")
        cutoff = TODAY - datetime.timedelta(days=days)
        return [row for row in (historical, recent)
                if datetime.date.fromisoformat(row["published_at"][:10]) >= cutoff]

    monkeypatch.setattr(devto.http, "request", relative_window_api)
    result = devto.search_devto("rust async", "2026-08-01", "2026-08-31", tags=tags)
    assert [row["id"] for row in result["articles"]] == [1]
    assert calls and all(days == 72 for days in calls)
    assert "error" not in result


@pytest.mark.parametrize("end", [None, "2026-10-11"])
def test_current_window_reach_covers_all_of_from_date(end):
    assert devto._window_days("2026-09-11", end) == 31


def _paged_api(pages, calls, fail_page=None, path="/api/articles"):
    def api(method, url, headers=None, **kwargs):
        parsed = urllib.parse.urlparse(url)
        if parsed.path != path:
            return []
        query = dict(urllib.parse.parse_qsl(parsed.query))
        page = int(query.get("page", "1"))
        calls.append(page)
        if page == fail_page:
            raise OSError("page down")
        return pages[page - 1] if page <= len(pages) else []
    return api


def _filler(start_id, count, published):
    return [_article(start_id + i, f"Rust filler {i}", tags=("rust",), published=published) for i in range(count)]


@pytest.mark.parametrize("tags", [None, ["rust"]])
def test_historical_window_pages_past_newer_articles(monkeypatch, tags):
    in_window = _article(1, "Rust async", tags=("rust",), published="2026-08-10T12:00:00Z")
    calls = []
    pages = [_filler(1000, devto.HISTORICAL_PER_PAGE, "2026-10-05T12:00:00Z"), [in_window]]
    path = "/api/articles" if tags else "/api/articles/search"
    monkeypatch.setattr(devto.http, "request", _paged_api(pages, calls, path=path))
    result = devto.search_devto("rust async", "2026-08-01", "2026-08-31", tags=tags)
    assert [row["id"] for row in result["articles"]] == [1]
    assert calls == [1, 2]


def test_historical_paging_stops_at_the_page_cap(monkeypatch):
    monkeypatch.setattr(devto, "HISTORICAL_MAX_PAGES", 3)
    calls = []
    pages = [_filler(1000 * n, devto.HISTORICAL_PER_PAGE, "2026-10-05T12:00:00Z") for n in range(1, 6)]
    monkeypatch.setattr(devto.http, "request", _paged_api(pages, calls))
    devto.search_devto("rust", "2026-08-01", "2026-08-31", tags=["rust"], search_query="")
    assert calls == [1, 2, 3]


def test_historical_paging_stops_at_the_time_budget(monkeypatch):
    monkeypatch.setattr(devto, "HISTORICAL_BUDGET_SECONDS", 0.0)
    calls = []
    pages = [_filler(1000 * n, devto.HISTORICAL_PER_PAGE, "2026-10-05T12:00:00Z") for n in range(1, 4)]
    monkeypatch.setattr(devto.http, "request", _paged_api(pages, calls))
    devto.search_devto("rust", "2026-08-01", "2026-08-31", tags=["rust"], search_query="")
    assert calls == [1]


def test_one_paging_budget_covers_every_endpoint(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(devto.time, "monotonic", lambda: clock[0])
    calls = []
    full = _filler(1000, devto.HISTORICAL_PER_PAGE, "2026-10-05T12:00:00Z")
    paged = _paged_api([full] * 5, calls)

    def slow_api(method, url, **kwargs):
        clock[0] += devto.HISTORICAL_BUDGET_SECONDS / 2 + 1
        return paged(method, url, **kwargs)

    monkeypatch.setattr(devto.http, "request", slow_api)
    devto.search_devto("rust", "2026-08-01", "2026-08-31", depth="deep", tags=["rust", "go", "zig"], search_query="")
    assert calls == [1, 2, 1, 1]


def test_later_page_failure_keeps_the_pages_already_fetched(monkeypatch):
    calls = []
    pages = [_filler(1000, devto.HISTORICAL_PER_PAGE, "2026-08-10T12:00:00Z")]
    monkeypatch.setattr(devto.http, "request", _paged_api(pages, calls, fail_page=2))
    result = devto.search_devto("rust", "2026-08-01", "2026-08-31", tags=["rust"], search_query="")
    assert calls == [1, 2]
    assert len(result["articles"]) == devto.TAG_PER_PAGE
    assert "error" not in result


@pytest.mark.parametrize("tagged", [False, True])
@pytest.mark.parametrize(("published", "expected_urls", "expected_state"), [
    ("2026-08-10T12:00:00Z", ["https://dev.to/someone/post-1"], "partial"),
    ("2026-10-05T12:00:00Z", [], "error"),
])
def test_malformed_later_page_reports_incomplete_source(
    monkeypatch, tagged, published, expected_urls, expected_state,
):
    from lib import schema

    monkeypatch.setattr(devto, "HISTORICAL_PER_PAGE", 1)
    path = "/api/articles" if tagged else "/api/articles/search"

    def request(method, url, **kwargs):
        parsed = urllib.parse.urlsplit(url)
        if parsed.path != path:
            return []
        if urllib.parse.parse_qs(parsed.query).get("page") == ["1"]:
            return [_article(1, "Rust async runtimes", tags=("rust",), published=published)]
        return {"error": "upstream temporarily unavailable"}

    monkeypatch.setattr(devto.http, "request", request)
    subquery = schema.SubQuery(label="primary", search_query="rust", ranking_query="rust", sources=["devto"])
    items, artifact = pipeline._retrieve_stream_impl(
        topic="rust", subquery=subquery, source="devto",
        config={"_devto_tags": ["rust"]} if tagged else {},
        depth="default", date_range=("2026-08-01", "2026-08-31"),
        runtime=None, mock=False,
    )

    assert [item["url"] for item in items] == expected_urls
    outcome = artifact["_source_outcome"]
    assert outcome["state"] == expected_state
    assert "page 2" in outcome["detail"]
    assert outcome["attempted"] is True


def test_historical_window_keeps_the_most_engaged_in_window_articles(monkeypatch):
    rows = [
        _article(i, f"Rust post {i}", tags=("rust",), published="2026-08-10T12:00:00Z", reactions=i)
        for i in range(1, 51)
    ]
    rows.append(_article(99, "Rust hot but late", tags=("rust",), published="2026-09-10T12:00:00Z", reactions=500))
    monkeypatch.setattr(devto.http, "request", _paged_api([rows], []))
    result = devto.search_devto("rust", "2026-08-01", "2026-08-31", tags=["rust"], search_query="")
    assert sorted(row["id"] for row in result["articles"]) == list(range(21, 51))


def test_unknown_tag_and_offtopic_search_stay_quiet(monkeypatch):
    _install(monkeypatch, FakeApi(search=[_article(9, "Weekly frontend news", tags=("webdev",))]))
    result = devto.search_devto("Taylor Swift", "2026-09-11", "2026-10-11")
    assert result["articles"] == []
    assert "error" not in result


def test_planner_quotes_are_stripped_from_the_search_query(monkeypatch):
    api = _install(monkeypatch, FakeApi())
    devto.search_devto("Claude Code", "2026-09-11", "2026-10-11", search_query='"Claude Code"')
    search_call = next(url for url in api.calls if "/search" in url)
    assert dict(urllib.parse.parse_qsl(urllib.parse.urlparse(search_call).query))["q"] == "Claude Code"


def test_partial_failure_keeps_results_and_total_failure_reports_error(monkeypatch):
    _install(monkeypatch, FakeApi(search=[_article(1, "Rust async runtimes", tags=("rust",))], fail={"tag"}))
    partial = devto.search_devto("rust async", "2026-09-11", "2026-10-11", tags=["rust"])
    assert [a["id"] for a in partial["articles"]] == [1]
    assert "error" not in partial
    assert partial["partial_error"] == "tag rust: tag feed down"

    fetch_memo.reset()
    _install(monkeypatch, FakeApi(fail={"tag", "search"}))
    failed = devto.search_devto("rust async", "2026-09-11", "2026-10-11", tags=["rust"])
    assert failed["articles"] == []
    assert "tag feed down" in failed["error"] and "search down" in failed["error"]
    assert "partial_error" not in failed


def test_search_failure_alongside_tag_results_reports_partial_coverage(monkeypatch):
    _install(monkeypatch, FakeApi(
        tags={"rust": [_article(2, "Rust ownership notes", tags=("rust",))]},
        fail={"search"},
    ))
    partial = devto.search_devto("rust async", "2026-09-11", "2026-10-11", tags=["rust"])
    assert [a["id"] for a in partial["articles"]] == [2]
    assert "error" not in partial
    assert partial["partial_error"] == "search: search down"


def test_separate_runs_refresh_articles_and_comments(monkeypatch):
    api = _install(monkeypatch, FakeApi())

    def search():
        return devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"], search_query="")

    with fetch_memo.run_scope():
        assert search()["articles"] == []
        assert devto._fetch_comments("1") == []
        api.tags["rust"] = [_article(1, "Rust", tags=("rust",))]
        api.comments["1"] = [{"body_html": "Updated"}]
        with fetch_memo.run_scope():
            assert [a["id"] for a in search()["articles"]] == [1]
            assert devto._fetch_comments("1")[0]["text"] == "Updated"
        assert search()["articles"] == []
        assert devto._fetch_comments("1") == []
    assert len(api.calls) == 6


def test_identical_requests_are_fetched_once(monkeypatch):
    api = _install(monkeypatch, FakeApi(tags={"rust": [_article(1, "Rust", tags=("rust",))]}))
    devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"], search_query="")
    devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"], search_query="")
    assert sum("tag=rust" in url for url in api.calls) == 1


def test_parse_maps_engagement_and_metadata():
    items = devto.parse_devto_response(
        {"articles": [_article(7, "Rust async runtimes", tags=("rust",), reactions=40, comments=9)]},
        query="rust async",
    )
    item = items[0]
    assert item["id"] == "7"
    assert item["engagement"] == {"reactions": 40, "comments": 9}
    assert item["date"] == "2026-10-05"
    assert item["author"] == "user7"
    assert item["metadata"]["ai_disclosure_level"] == "not_disclosed"
    assert 0 < item["relevance"] <= 1


def _source_items(articles):
    parsed = devto.parse_devto_response({"articles": articles}, query="rust")
    return normalize.normalize_source_items("devto", parsed, "2026-09-11", "2026-10-11")


def test_historical_comments_rank_by_replies_through_cutoff(monkeypatch):
    _install(monkeypatch, FakeApi(comments={"1": [
        {"body_html": "Future", "created_at": "2026-10-11"},
        {"body_html": "Unknown"},
        {"body_html": "Earlier", "created_at": "2026-10-06",
         "children": [{"created_at": "2026-10-11"}, {}]},
        {"body_html": "On cutoff", "created_at": "2026-10-11T00:30:00+01:00",
         "children": [{"created_at": "2026-10-10T23:59:59Z"}]},
    ]}))
    items = _source_items([_article(1, "Rust one", comments=4)])
    items = pipeline._finalize_items_by_source({"devto": items}, to_date="2026-10-10")["devto"]
    assert [(c["excerpt"], c["score"], c["date"]) for c in items[0].metadata["top_comments"]] == [
        ("On cutoff", 1, "2026-10-10"), ("Earlier", 0, "2026-10-06"),
    ]


def test_enrichment_targets_ranked_survivors_and_drops_spam(monkeypatch):
    api = _install(monkeypatch, FakeApi(comments={
        "1": [
            {"body_html": "<p>Great &amp; useful</p>", "user": {"username": "alice"}, "children": [{}, {}]},
            {"body_html": "<p>Official update tr.ee/dev-to</p>", "user": {"username": "bot"}, "children": []},
        ],
        "3": [{"body_html": "<p>Nice</p>", "user": {"username": "bob"}, "children": []}],
    }))
    items = _source_items([
        _article(1, "Rust one", comments=4),
        _article(2, "Rust two", comments=0),
        _article(3, "Rust three", comments=1),
        _article(4, "Rust four", comments=5),
    ])
    devto.enrich_source_items(items, top_k=2)

    first = items[0].metadata["top_comments"]
    assert [c["excerpt"] for c in first] == ["Great & useful"]
    assert first[0]["score"] == 2 and first[0]["author"] == "alice"
    assert not items[1].metadata.get("top_comments")
    assert items[2].metadata["top_comments"][0]["excerpt"] == "Nice"
    assert not items[3].metadata.get("top_comments")
    assert not any("a_id=2" in url or "a_id=4" in url for url in api.calls)


def test_normalized_item_carries_comments_into_snippet_and_container():
    parsed = devto.parse_devto_response({"articles": [_article(5, "Rust five")]}, query="rust")
    parsed[0]["top_comments"] = [{"author": "c", "text": "Solid write-up", "replies": 1}]
    item = normalize.normalize_source_items("devto", parsed, "2026-09-11", "2026-10-11")[0]
    assert item.container == "dev.to"
    assert item.metadata["top_comments"][0]["excerpt"] == "Solid write-up"
    assert "Solid write-up" in item.body


def _diagnose_sources(argv, config=None):
    import json

    from tests.test_diagnose_compat import FAKE_KEYLESS_CONFIG, _run_cli

    rc, out = _run_cli(["--diagnose", *argv], {**FAKE_KEYLESS_CONFIG, **(config or {})})
    assert rc == 0
    return json.loads(out)["available_sources"]


def test_cli_devto_tags_activate_the_source_through_diagnose():
    assert "devto" not in _diagnose_sources([])
    assert "devto" in _diagnose_sources(["--devto-tags", "rust"])


def test_cli_devto_tags_survive_an_explicit_search_list():
    assert "devto" in _diagnose_sources(["--devto-tags", "rust", "--search", "reddit"])


def test_exclude_sources_beats_devto_tags():
    assert "devto" not in _diagnose_sources(["--devto-tags", "rust"], {"EXCLUDE_SOURCES": "devto"})


def test_shortener_hidden_in_href_is_dropped(monkeypatch):
    _install(monkeypatch, FakeApi(comments={"1": [
        {"body_html": '<p><a href="https://tr.ee/dev-to">Official platform update</a></p>', "user": {"username": "bot"}, "children": []},
        {"body_html": "<p>Real feedback</p>", "user": {"username": "dev"}, "children": []},
    ]}))
    assert [c["text"] for c in devto._fetch_comments("1")] == ["Real feedback"]


def test_concurrent_misses_fetch_a_url_once(monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    calls = []
    lock = threading.Lock()

    def slow_request(method, url, headers=None, **kwargs):
        with lock:
            calls.append(url)
        time.sleep(0.05)
        return [_article(1, "Rust", tags=("rust",))]

    monkeypatch.setattr(devto.http, "request", slow_request)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: devto._get_list("https://dev.to/api/articles?tag=rust"), range(4)))
    assert len(calls) == 1
    assert all(r[0]["id"] == 1 for r in results)


def test_doctor_reports_devto_as_opt_in_until_enabled():
    from lib import doctor

    assert doctor._devto_record({})["status"] == "opt-in"
    assert doctor._devto_record({"INCLUDE_SOURCES": "devto"})["status"] == "ok"


def test_doctor_never_live_probes_devto():
    from lib import doctor

    assert "devto" not in doctor._probeable_sources()


def test_unexpected_response_shape_is_an_error_not_an_empty_result(monkeypatch):
    calls = []

    def object_response(method, url, headers=None, **kwargs):
        calls.append(url)
        return {"error": "changed"}

    monkeypatch.setattr(devto.http, "request", object_response)
    result = devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"])
    assert result["articles"] == []
    assert "unexpected dev.to response shape" in result["error"]
    devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=["rust"])
    assert len(calls) == 4


def test_requests_carry_a_total_deadline(monkeypatch):
    seen = {}

    def capture(method, url, headers=None, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(devto.http, "request", capture)
    before = time.monotonic()
    devto._get_list("https://dev.to/api/articles?tag=rust")
    after = time.monotonic()
    assert seen["owned_get"] is True
    deadline = seen["deadline_monotonic"]
    assert isinstance(deadline, float)
    assert before < deadline <= after + devto.REQUEST_DEADLINE_SECONDS


def test_enrichment_stops_waiting_at_its_time_limit(monkeypatch):
    import threading
    import time

    release = threading.Event()

    def stuck(article_id):
        release.wait(5)
        return [{"author": "a", "text": "late", "replies": 0}]

    monkeypatch.setattr(devto, "_fetch_comments", stuck)
    monkeypatch.setattr(devto, "ENRICH_WAIT_SECONDS", 0.2)
    items = _source_items([_article(1, "Rust one", comments=3)])
    started = time.monotonic()
    devto.enrich_source_items(items)
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 2
    assert not items[0].metadata.get("top_comments")


@pytest.mark.parametrize(("tags", "search_query"), [(["rust"], ""), (None, "rust")])
def test_search_window_uses_utc_day_for_offset_bearing_published_at(monkeypatch, tags, search_query):
    fetch_memo.reset()
    articles = [
        _article(1, "Rust start inside UTC", tags=("rust",), published="2026-09-10T23:30:00-02:00"),
        _article(2, "Rust start before UTC", tags=("rust",), published="2026-09-11T00:30:00+02:00"),
        _article(3, "Rust end inside UTC", tags=("rust",), published="2026-10-12T00:30:00+02:00"),
        _article(4, "Rust end after UTC", tags=("rust",), published="2026-10-11T23:30:00-02:00"),
    ]
    _install(monkeypatch, FakeApi(tags={"rust": articles}, search=articles))
    result = devto.search_devto("rust", "2026-09-11", "2026-10-11", tags=tags, search_query=search_query)
    assert sorted(article["id"] for article in result["articles"]) == [1, 3]


def test_parse_normalizes_offset_bearing_and_malformed_published_at():
    items = devto.parse_devto_response(
        {
            "articles": [
                _article(1, "Rust plus offset", published="2026-10-12T00:30:00+02:00"),
                _article(2, "Rust minus offset", published="2026-10-11T23:30:00-02:00"),
                _article(3, "Rust bad date", published="not-a-date"),
            ]
        },
        query="rust",
    )
    assert [item["date"] for item in items] == ["2026-10-11", "2026-10-12", None]
