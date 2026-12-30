"""Tests for scripts/lib/web_search_keyless.py — keyless web search floor."""

import datetime as _dt
from pathlib import Path
from unittest import mock

import pytest

from lib import grounding, health, http, normalize, web_search_keyless

_DDG_HTML = """
<div class="result">
  <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpost&amp;rut=x">First &amp; Best</a>
  <a class="result__snippet" href="//x">A snippet about the <b>topic</b>.</a>
</div>
<div class="result">
  <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fnews.example.org%2Fa">Second result</a>
  <a class="result__snippet" href="//y">Second snippet.</a>
</div>
"""


class TestKeylessSearch:
    def test_ddg_parsing_happy_path(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            items, artifact = web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"), {})
        assert len(items) == 2
        assert items[0]["url"] == "https://example.com/post"
        assert items[0]["title"] == "First & Best"
        assert items[0]["source_domain"] == "example.com"
        assert "snippet about the topic" in items[0]["snippet"]
        assert artifact["keyless_backend"] == "ddg"
        # Floor relevance is below the paid backends' 0.8.
        assert items[0]["relevance"] < 0.8

    def test_item_shape_matches_grounding_backends(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            items, _ = web_search_keyless.keyless_search("topic", ("2026-02-25", "2026-03-27"), {})
        required = {"id", "title", "url", "source_domain", "snippet", "date", "relevance", "why_relevant"}
        assert required.issubset(items[0].keys())

    def test_current_window_tags_undated_items_for_normalize(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            items, _ = web_search_keyless.keyless_search("topic", ("2026-02-25", "2999-12-31"), {})
        assert all(item["metadata"] == {"date_window_basis": "keyless_current"} for item in items)

    def test_historical_window_leaves_items_untagged(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            items, _ = web_search_keyless.keyless_search("topic", ("2020-01-01", "2020-01-31"), {})
        assert items and all("metadata" not in item for item in items)

    def test_count_cap(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            items, _ = web_search_keyless.keyless_search("topic", ("2026-02-25", "2026-03-27"), {}, count=1)
        assert len(items) == 1

    def test_ddg_down_no_searxng_returns_degraded(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=None):
            items, artifact = web_search_keyless.keyless_search("topic", ("2026-02-25", "2026-03-27"), {})
        assert items == []
        assert artifact["reason"] == "keyless-search-unavailable"

    def test_searxng_fallback_when_ddg_empty(self):
        searxng_payload = {"results": [
            {"url": "https://searxng.example/a", "title": "SX A", "content": "sx snippet"},
        ]}
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=None), \
             mock.patch.object(web_search_keyless.http, "get", return_value=searxng_payload):
            items, artifact = web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"})
        assert len(items) == 1
        assert items[0]["url"] == "https://searxng.example/a"
        assert artifact["keyless_backend"] == "searxng"

    def test_undated_html_does_not_block_historical_searxng(self):
        window = ("2020-02-25", "2020-03-26")
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example"}
        payload = {"results": [{"title": "In range", "url": "https://example.org/story",
                                "publishedDate": "2020-03-01"}]}
        with mock.patch.object(http, "get_text", return_value=_DDG_HTML), \
             mock.patch.object(http, "get", return_value=payload) as get:
            items, artifact = grounding.web_search("topic", window, cfg, backend="keyless")
        get.assert_called_once()
        assert artifact["keyless_backend"] == "searxng"
        assert artifact["keyless_rungs"]["ddg"] == "empty"
        kept = normalize.normalize_source_items("grounding", items, *window)
        assert [item.url for item in kept] == ["https://example.org/story"]

    def test_searxng_first_historical_window_requires_dates(self):
        window = ("2020-02-25", "2020-03-26")
        payload = {"results": [
            {"url": "https://sx.example/a", "title": "A", "publishedDate": "2020-03-10T12:00:00"},
            {"url": "https://sx.example/b", "title": "B"},
            {"url": "https://sx.example/c", "title": "C", "publishedDate": "2020-02-01"},
        ]}
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "1"}
        with mock.patch.object(http, "get_text") as get_text, \
             mock.patch.object(http, "get", return_value=payload) as get:
            items, artifact = web_search_keyless.keyless_search("topic", window, cfg)
        get_text.assert_not_called()
        assert "time_range" not in get.call_args[0][0]
        assert artifact["keyless_backend"] == "searxng"
        assert [item["id"] for item in items] == ["WK1", "WK2", "WK3"]
        assert [item["date"] for item in items] == ["2020-03-10", None, "2020-02-01"]
        assert "metadata" not in items[1]
        kept = normalize.normalize_source_items("grounding", items, *window)
        assert [item.url for item in kept] == ["https://sx.example/a"]

    @pytest.mark.parametrize("historical", [True, False])
    def test_grounding_filters_before_searxng_limit(self, historical):
        end = _dt.date(2020, 3, 26) if historical else _dt.datetime.now(_dt.timezone.utc).date()
        window = ((end - _dt.timedelta(days=2)).isoformat(), end.isoformat())
        rows = [{"url": f"https://sx.example/{i}", "title": "Old", "publishedDate": "2010-01-01"}
                for i in range(5)]
        if historical:
            rows.append({"url": "https://sx.example/undated", "title": "Undated"})
        rows.append({"url": "https://sx.example/current", "title": "Current", "publishedDate": end.isoformat()})
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "1"}
        with mock.patch.object(http, "get_text") as get_text, \
             mock.patch.object(http, "get", return_value={"results": rows}):
            items, artifact = grounding.web_search("topic", window, cfg, backend="keyless")
        get_text.assert_not_called()
        assert artifact["resultCount"] == 1
        assert [item["id"] for item in items] == ["WK1"]
        kept = normalize.normalize_source_items("grounding", items, *window)
        assert [item.url for item in kept] == ["https://sx.example/current"]

    @pytest.mark.parametrize("day,expected", [("2020-03-25", "searxng"), ("2019-01-01", "ddg")])
    def test_historical_reddit_dates_from_archive_before_fallback(self, day, expected):
        window = ("2020-03-24", "2020-03-26")
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "1"}
        thread = "https://www.reddit.com/r/python/comments/abc123/test/"
        post = {"id": "abc123", "title": "Python test", "score": 12, "num_comments": 0,
                "created_utc": _dt.datetime.fromisoformat(day + "T12:00:00+00:00").timestamp(),
                "subreddit": "python", "permalink": "/r/python/comments/abc123/test/",
                "author": "op", "selftext": "Archived post"}

        def respond(url, **kwargs):
            if "/posts/ids" in url:
                return {"data": [post]}
            if "/comments/tree" in url:
                return {"data": []}
            assert url.startswith("https://sx.example/search?")
            return {"results": [{"url": thread, "title": "Python test"}]}

        with mock.patch.object(http, "get_text", return_value=_DDG_HTML) as get_text, \
             mock.patch.object(http, "get", side_effect=respond) as get:
            items, artifact = grounding.web_search("topic", window, cfg, backend="keyless")
        assert sum("/posts/ids" in call.args[0] for call in get.call_args_list) == 1
        assert artifact["keyless_backend"] == expected
        kept = normalize.normalize_source_items("grounding", items, *window)
        if expected == "searxng":
            get_text.assert_not_called()
            assert items[0]["date"] == day
            assert items[0]["snippet"] == "Archived post"
            assert [item.url for item in kept] == [thread]
        else:
            get_text.assert_called_once()
            assert artifact["keyless_searxng"] == "empty"
            assert kept == []

    def test_historical_searxng_respects_reddit_exclusion(self):
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "1",
               "EXCLUDE_SOURCES": "reddit"}
        thread = "https://www.reddit.com/r/python/comments/abc123/test/"
        payload = {"results": [{"url": thread, "title": "Python test"}]}
        with mock.patch.object(http, "get_text", return_value=_DDG_HTML), \
             mock.patch.object(http, "get", return_value=payload) as get:
            _, artifact = grounding.web_search("topic", ("2020-03-24", "2020-03-26"), cfg, backend="keyless")
        get.assert_called_once()
        assert artifact["keyless_backend"] == "ddg"

    def test_stale_only_searxng_falls_back_to_current_undated_html(self):
        today = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
        payload = {"results": [{"url": "https://sx.example/old", "title": "Old", "publishedDate": "2010-01-01"}]}
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "1"}
        with mock.patch.object(http, "get_text", return_value=_DDG_HTML), \
             mock.patch.object(http, "get", return_value=payload) as get:
            items, artifact = grounding.web_search("topic", (today, today), cfg, backend="keyless")
        get.assert_called_once()
        assert artifact["keyless_searxng"] == "empty"
        assert artifact["keyless_backend"] == "ddg"
        kept = normalize.normalize_source_items("grounding", items, today, today)
        assert len(kept) == 2
        assert all(item.date_confidence == "low" for item in kept)

    def test_searxng_first_current_hint_is_not_a_date_guarantee(self):
        today = _dt.datetime.now(_dt.timezone.utc).date()
        window = ((today - _dt.timedelta(days=2)).isoformat(), today.isoformat())
        payload = {"results": [{"url": "https://sx.example/a", "title": "A"}]}
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "yes"}
        with mock.patch.object(http, "get_text") as get_text, \
             mock.patch.object(http, "get", return_value=payload) as get:
            items, artifact = grounding.web_search("site:reddit.com topic", window, cfg, backend="keyless")
        get_text.assert_not_called()
        assert "time_range=month" in get.call_args[0][0]
        assert artifact["keyless_rungs"] == {}
        assert items[0]["metadata"] == {"date_window_basis": "keyless_current"}
        kept = normalize.normalize_source_items("grounding", items, *window)
        assert len(kept) == 1 and kept[0].date_confidence == "low"

    @pytest.mark.parametrize("html", [_DDG_HTML, None])
    def test_searxng_first_falls_back_only_once(self, html):
        cfg = {"LAST30DAYS_SEARXNG_URL": "https://sx.example", "LAST30DAYS_SEARXNG_FIRST": "true"}
        with mock.patch.object(http, "get_text", return_value=html), \
             mock.patch.object(http, "get", return_value={"results": []}) as get:
            items, artifact = web_search_keyless.keyless_search("topic", ("2020-01-01", "2020-01-02"), cfg)
        get.assert_called_once()
        assert artifact["keyless_searxng"] == "empty"
        assert artifact["keyless_backend"] == ("ddg" if html else "startpage")
        assert len(items) == (2 if html else 0)

    def test_searxng_first_ignored_without_url(self):
        with mock.patch.object(http, "get_text", return_value=_DDG_HTML), \
             mock.patch.object(http, "get") as get:
            _, artifact = web_search_keyless.keyless_search(
                "topic", ("2020-01-01", "2020-01-02"), {"LAST30DAYS_SEARXNG_FIRST": "1"})
        get.assert_not_called()
        assert artifact["keyless_backend"] == "ddg"

    def test_searxng_time_range_buckets(self):
        tr = web_search_keyless._searxng_time_range
        today = _dt.datetime.now(_dt.timezone.utc).date()
        for age, expected in [(0, "day"), (7, "month"), (27, "month"), (28, "year"),
                              (30, "year"), (364, "year"), (365, None)]:
            assert tr(((today - _dt.timedelta(days=age)).isoformat(), today.isoformat())) == expected
        assert tr(None) is None
        assert tr(("bad", today.isoformat())) is None

    def test_searxng_without_window_has_no_server_bounds(self):
        payload = {"results": [{"url": "https://sx.example/a", "title": "A", "content": ""}]}
        with mock.patch.object(http, "get", return_value=payload) as get:
            items = web_search_keyless._search_searxng("q", 5, "https://sx.example")
        assert "time_range" not in get.call_args[0][0]
        assert "metadata" not in items[0]

    @staticmethod
    def _thread_only(item):
        return "reddit.com/r/" in item["url"]

    def test_searxng_filter_runs_before_the_result_cap(self):
        junk = [{"url": f"https://example.com/{i}", "title": "x", "content": "x"} for i in range(30)]
        threads = [
            {"url": f"https://www.reddit.com/r/LocalLLaMA/comments/t{i}/", "title": "t", "content": "t"}
            for i in range(3)
        ]
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""), \
             mock.patch.object(web_search_keyless.http, "get", return_value={"results": junk + threads}):
            items, artifact = web_search_keyless.keyless_search(
                "site:reddit.com topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
                count=2, accept_result=self._thread_only,
            )
        # The first 30 links are not threads, yet the threads that follow are kept, in order, up to the cap.
        assert [item["url"] for item in items] == [t["url"] for t in threads[:2]]
        assert artifact["keyless_backend"] == "searxng"

    def test_searxng_scan_stays_bounded_when_nothing_is_accepted(self):
        junk = [{"url": f"https://example.com/{i}", "title": "x", "content": "x"} for i in range(400)]
        late = {"url": "https://www.reddit.com/r/LocalLLaMA/comments/late/", "title": "t", "content": "t"}
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""), \
             mock.patch.object(web_search_keyless.http, "get", return_value={"results": junk + [late]}):
            items, _ = web_search_keyless.keyless_search(
                "site:reddit.com topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
                count=5, accept_result=self._thread_only,
            )
        assert items == []

    @pytest.mark.parametrize("failure, state", [
        (http.HTTPError("HTTP 403: refused", 403), "blocked"),
        (http.HTTPError("HTTP 429: slow down", 429), "throttled"),
        (http.HTTPError("HTTP 500: broken", 500), "error"),
        (http.DeadlineExceeded(), "timeout"),
    ])
    def test_searxng_failure_is_reported_on_its_own_rung(self, failure, state):
        def fail(*args, **kwargs):
            http._record_failure(failure)
            raise failure

        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""), \
             mock.patch.object(web_search_keyless.http, "get", side_effect=fail):
            items, artifact = web_search_keyless.keyless_search(
                "site:reddit.com topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
                accept_result=self._thread_only,
            )
        assert items == []
        assert artifact["keyless_searxng"] == state
        # The HTML rungs keep their own states and the rung map stays HTML-only.
        assert "searxng" not in artifact["keyless_rungs"]
        assert all(artifact["keyless_rungs"][rung] == "empty" for rung in web_search_keyless.RUNGS)

    def test_ordinary_http_timeout_is_a_searxng_timeout_but_not_a_run_cutoff(self):
        failure = http.HTTPError("request timed out", outcome_state=health.TIMEOUT)
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""),              mock.patch.object(web_search_keyless.http, "get", side_effect=failure):
            items, artifact = web_search_keyless.keyless_search(
                "site:reddit.com topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
            )
        assert items == [] and artifact["keyless_searxng"] == "timeout"
        # Only the shared deadline ends the run, so this stays an ordinary unavailable result.
        assert artifact["reason"] == "keyless-search-unavailable"
        assert "_source_outcome" not in artifact

    @pytest.mark.parametrize("status, state", [(403, "blocked"), (429, "throttled")])
    def test_refusal_statuses_win_over_a_timeout_outcome(self, status, state):
        failure = http.HTTPError(f"HTTP {status}", status, outcome_state=health.TIMEOUT)
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""),              mock.patch.object(web_search_keyless.http, "get", side_effect=failure):
            _, artifact = web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
            )
        assert artifact["keyless_searxng"] == state

    def test_searxng_clean_miss_is_reported_as_empty(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""), \
             mock.patch.object(web_search_keyless.http, "get", return_value={"results": []}):
            items, artifact = web_search_keyless.keyless_search(
                "site:reddit.com topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
            )
        assert items == [] and artifact["keyless_searxng"] == "empty"
        assert "searxng" not in artifact["keyless_rungs"]

    def test_searxng_rung_never_enters_the_shared_rung_health(self):
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=""), \
             mock.patch.object(web_search_keyless.http, "get",
                               side_effect=http.HTTPError("HTTP 403: refused", 403)):
            web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"),
                {"LAST30DAYS_SEARXNG_URL": "https://searxng.example"},
            )
        assert "searxng" not in web_search_keyless.rung_health()

    def test_skips_non_http_results(self):
        html = '<a class="result__a" href="//duckduckgo.com/l/?uddg=javascript%3Avoid(0)">bad</a>'
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=html):
            items, _ = web_search_keyless.keyless_search("topic", ("2026-02-25", "2026-03-27"), {})
        assert items == []


# Startpage marks each hit with an <a class="result-title result-link …"> whose
# href is the target and whose <h2> is the title; the emotion <style> block
# (inline CSS) must never leak into the parsed title. Description follows in a
# <p class="…description…">.
_STARTPAGE_HTML = """
<a class="result-title result-link css-1bggj8v" href="https://example.com/post" data-testid="gl-title-link">
  <style data-emotion="css i3irj7">.css-i3irj7{line-height:18px;color:#2E39B3;}</style>
  <h2 class="wgl-title css-i3irj7">First &amp; Best Result</h2>
</a>
<p class="description css-abc">A snippet about the topic.</p>
<a class="result-title result-link css-1bggj8v" href="https://news.example.org/a" data-testid="gl-title-link">
  <h2 class="wgl-title css-i3irj7">Second result</h2>
</a>
<p class="description css-abc">Second snippet.</p>
"""


class TestStartpageFallback:
    def _get_text(self, startpage_html):
        # DuckDuckGo yields nothing (its datacenter-IP 202 challenge page has no
        # result anchors); Startpage yields real results.
        def side_effect(url, *args, **kwargs):
            return startpage_html if "startpage.com" in url else ""
        return side_effect

    def test_startpage_used_when_ddg_empty(self):
        with mock.patch.object(
            web_search_keyless.http, "get_text",
            side_effect=self._get_text(_STARTPAGE_HTML),
        ):
            items, artifact = web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"), {})
        assert artifact["keyless_backend"] == "startpage"
        assert artifact.get("reason") is None
        assert len(items) == 2
        assert items[0]["url"] == "https://example.com/post"
        # The inline <style> CSS must not bleed into the title.
        assert items[0]["title"] == "First & Best Result"
        assert "css-" not in items[0]["title"]
        assert items[0]["snippet"] == "A snippet about the topic."
        assert items[0]["source_domain"] == "example.com"

    def test_ddg_preferred_over_startpage(self):
        # When DuckDuckGo returns results, Startpage is not consulted.
        with mock.patch.object(web_search_keyless.http, "get_text", return_value=_DDG_HTML):
            _, artifact = web_search_keyless.keyless_search(
                "topic", ("2026-02-25", "2026-03-27"), {})
        assert artifact["keyless_backend"] == "ddg"


class TestStripHtml:
    def test_strips_style_block_contents(self):
        got = web_search_keyless._strip_html(
            "<style>.a{color:red}</style><h2>Title</h2>")
        assert got == "Title"


# --- Brave HTML rung -------------------------------------------------------

_BRAVE_FIXTURE = (
    Path(__file__).resolve().parent.parent / "fixtures" / "brave_reddit_serp.html"
).read_text(encoding="utf-8")
_REDDIT_QUERY = "site:reddit.com kanye west"
_WINDOW = ("2026-10-16", "2026-11-15")


@pytest.fixture(autouse=True)
def _fresh_rung_health():
    web_search_keyless.reset_rung_health()
    yield
    web_search_keyless.reset_rung_health()


def _failing(status):
    """A get_text stand-in that fails the way the transport does: the
    HTTPError reaches the failure sink and the call returns None."""
    def fail():
        http._record_failure(http.HTTPError(f"HTTP {status}", status))
        return None
    return fail


def _by_host(brave=None, ddg="", startpage=""):
    """Route get_text by host; a callable answers for its rung."""
    calls = []

    def side_effect(url, *args, **kwargs):
        calls.append(url)
        for host, answer in (("search.brave.com", brave), ("duckduckgo.com", ddg),
                             ("startpage.com", startpage)):
            if host in url:
                return answer() if callable(answer) else answer
        raise AssertionError(f"unexpected url {url}")
    return side_effect, calls


class TestBraveParse:
    def test_captured_serp_yields_dated_reddit_results(self):
        now = _dt.datetime(2026, 11, 15, tzinfo=_dt.timezone.utc)
        items = web_search_keyless.parse_brave(_BRAVE_FIXTURE, 50, now=now)
        urls = [i["url"] for i in items]
        assert len(items) >= 10
        assert "https://www.reddit.com/r/Kanye/comments/1xattdz/debunked_north_west_is_not_pregnant_with_ken/" in urls
        # Each web result is read once: the inline comment cards under a result
        # repeat its link and are not results of their own.
        assert len(urls) == len(set(urls))
        first = next(i for i in items if "1xattdz" in i["url"])
        assert first["title"].endswith(
            "Debunked: North West is not pregnant with Ken Carson’s baby and they never dated")
        assert "Kanye's daughter" in first["snippet"]
        # "1 month ago" on the capture day.
        assert first["date"] == "2026-10-16"
        assert first["source_domain"] == "www.reddit.com"

    def test_count_caps_results(self):
        assert len(web_search_keyless.parse_brave(_BRAVE_FIXTURE, 3)) == 3

    def test_page_with_no_results_parses_empty(self):
        assert web_search_keyless.parse_brave("<html><body>nothing</body></html>", 10) == []


class TestBraveRung:
    def test_reddit_query_tries_brave_first(self):
        side_effect, calls = _by_host(brave=_BRAVE_FIXTURE, ddg=_DDG_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            items, artifact = web_search_keyless.keyless_search(
                _REDDIT_QUERY, _WINDOW, {}, count=20)
        assert artifact["keyless_backend"] == "brave"
        assert all("search.brave.com" in url for url in calls)
        assert items and all("reddit.com" in i["url"] for i in items)
        assert artifact["keyless_rungs"] == {"brave": "ok"}

    def test_other_queries_never_use_brave(self):
        side_effect, calls = _by_host(brave=_BRAVE_FIXTURE, ddg=_DDG_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            _, artifact = web_search_keyless.keyless_search("kanye west", _WINDOW, {})
        assert artifact["keyless_backend"] == "ddg"
        assert not any("brave" in url for url in calls)

    def test_month_freshness_reaches_every_rung(self):
        side_effect, calls = _by_host(brave="", ddg="", startpage="")
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {}, freshness="month")
        brave, ddg, startpage = calls
        assert "tf=pm" in brave
        assert "df=m" in ddg
        assert "with_date=m" in startpage

    def test_brave_429_falls_through_to_ddg_then_startpage(self):
        side_effect, calls = _by_host(brave=_failing(429), ddg="", startpage=_STARTPAGE_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            items, artifact = web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
        assert [u.split("/")[2] for u in calls] == [
            "search.brave.com", "html.duckduckgo.com", "www.startpage.com"]
        assert artifact["keyless_backend"] == "startpage"
        assert items
        assert artifact["keyless_rungs"] == {
            "brave": "throttled", "ddg": "empty", "startpage": "ok"}
        assert web_search_keyless.rung_health()["brave"] == "throttled"

    def test_brave_403_skips_brave_for_the_rest_of_the_run(self):
        side_effect, calls = _by_host(brave=_failing(403), ddg=_DDG_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
            calls.clear()
            _, artifact = web_search_keyless.keyless_search(
                "site:reddit.com another topic", _WINDOW, {})
        assert not any("brave" in url for url in calls)
        assert artifact["keyless_backend"] == "ddg"
        assert artifact["keyless_rungs"]["brave"] == "skipped"
        assert web_search_keyless.rung_health()["brave"] == "blocked"

    def test_seeded_brave_skip_goes_straight_to_ddg_and_startpage(self):
        # The seam a persisted health cache seeds at run start.
        web_search_keyless.seed_rung_health({"brave": "blocked"})
        side_effect, calls = _by_host(brave=_BRAVE_FIXTURE, ddg="", startpage=_STARTPAGE_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            _, artifact = web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
        assert [u.split("/")[2] for u in calls] == ["html.duckduckgo.com", "www.startpage.com"]
        assert artifact["keyless_rungs"]["brave"] == "skipped"

    def test_one_failed_page_does_not_skip_a_rung(self):
        side_effect, calls = _by_host(brave=_failing(500), ddg=_DDG_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
            calls.clear()
            web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
        assert any("brave" in url for url in calls)
        assert web_search_keyless.rung_health()["brave"] == "error"

    def test_ddg_challenge_page_counts_as_throttled(self):
        challenge = '<div class="anomaly-modal__title">Unfortunately, bots use DuckDuckGo too.</div>'
        side_effect, calls = _by_host(ddg=challenge, startpage=_STARTPAGE_HTML)
        with mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search("topic", _WINDOW, {})
            calls.clear()
            _, artifact = web_search_keyless.keyless_search("topic", _WINDOW, {})
        assert not any("duckduckgo" in url for url in calls)
        assert artifact["keyless_rungs"] == {"ddg": "skipped", "startpage": "ok"}

    def test_startpage_proof_of_work_page_counts_as_throttled(self):
        challenge = (
            '"v1.26.4" {"rules":{"algorithm":"fast","difficulty":4},'
            '"challenge":{"issuedAt":"2026-11-16T02:47:50Z","difficulty":4}}'
        )
        side_effect, _calls = _by_host(ddg=_DDG_HTML, startpage=challenge)
        with mock.patch.object(web_search_keyless, "_ddg_rung", return_value=([], "empty")), \
             mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search("topic", _WINDOW, {})
        assert web_search_keyless.rung_health()["startpage"] == "throttled"

    def test_rung_failures_still_reach_the_callers_sink(self):
        side_effect, _calls = _by_host(brave=_failing(429), ddg=_DDG_HTML)
        with http.capture_failures() as failures, \
             mock.patch.object(web_search_keyless.http, "get_text", side_effect=side_effect):
            web_search_keyless.keyless_search(_REDDIT_QUERY, _WINDOW, {})
        assert [f.status_code for f in failures] == [429]


def test_domain_matches_grounding_domain_normalization():
    from lib import grounding

    samples = [
        "https://WWW.Reddit.COM/r/python",
        "https://Example.ORG/path?q=1",
        "  https://Sub.Domain.IO/page  ",
        "https://Spaced.Example.COM /path",
        "",
        "not-a-url",
        "://missing-scheme",
    ]
    for url in samples:
        assert web_search_keyless._domain(url) == grounding._domain(url), url

    assert web_search_keyless._domain("http://[invalid") == ""


def test_parse_ddg_unescapes_html_entities_in_href():
    page = """
    <div class="result">
      <a class="result__a" href="https://example.com/watch?v=abc&amp;t=30">Direct link</a>
      <a class="result__snippet" href="//x">Direct snippet.</a>
    </div>
    <div class="result">
      <a class="result__a" href="//example.com/search?q=a&amp;page=2">Protocol relative</a>
      <a class="result__snippet" href="//y">Relative snippet.</a>
    </div>
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?kh=-1&amp;uddg=https%3A%2F%2Fexample.com%2Fpost%3Fa%3D1%26b%3D2&amp;rut=123">Redirect link</a>
      <a class="result__snippet" href="//z">Redirect snippet.</a>
    </div>
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?kh=-1&amp;uddg=javascript%3Aalert(1)">Unsafe scheme</a>
      <a class="result__snippet" href="//w">Ignored.</a>
    </div>
    """
    items = web_search_keyless.parse_ddg(page, 10)
    assert [item["url"] for item in items] == [
        "https://example.com/watch?v=abc&t=30",
        "https://example.com/search?q=a&page=2",
        "https://example.com/post?a=1&b=2",
    ]
    assert [item["title"] for item in items] == [
        "Direct link",
        "Protocol relative",
        "Redirect link",
    ]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("q=topic&copy=1", "q=topic&copy=1"),
        ("q=topic&copycat=1", "q=topic&copycat=1"),
        ("q=topic&notit;=1", "q=topic&notit;=1"),
        ("q=topic&amp;copy=1", "q=topic&copy=1"),
        ("q=topic&#x26;copy=1", "q=topic&copy=1"),
        ("q=&copy!", "q=©!"),
    ],
)
def test_keyless_search_decodes_ddg_href_as_an_attribute(query, expected):
    page = f'<a class="result__a" href="https://example.com/search?{query}">Result</a>'
    with mock.patch.object(http, "get_text", return_value=page):
        items, _ = web_search_keyless.keyless_search("topic", _WINDOW, {})

    assert [item["url"] for item in items] == [f"https://example.com/search?{expected}"]


def test_keyless_search_keeps_ddg_href_when_numeric_decoder_fails(monkeypatch):
    page = """
    <a class="result__a" href="https://example.com/search?q=a&#38;page=1">First</a>
    <a class="result__a" href="https://example.com/search?q=b&amp;page=2">Second</a>
    """
    unescape = web_search_keyless.html.unescape

    def unescape_with_failure(text):
        if text == "&#38;":
            raise ValueError("numeric reference failed to decode")
        return unescape(text)

    monkeypatch.setattr(web_search_keyless.html, "unescape", unescape_with_failure)
    with mock.patch.object(http, "get_text", return_value=page):
        items, _ = web_search_keyless.keyless_search("topic", _WINDOW, {})

    assert [item["url"] for item in items] == [
        "https://example.com/search?q=a&#38;page=1",
        "https://example.com/search?q=b&page=2",
    ]
