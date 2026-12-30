"""The background lane for a quiet, confirmed person.

The web backend is faked at ``grounding.web_search`` / ``grounding.exa_search``
and page reads at the lane's ``fetch`` seam, so no test touches the network.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest
from lib import grounding, http, person, person_background, render, schema

NAME = "Dana Okafor"
EMPLOYER = "Northwind Freight"
TO_DATE = "2026-12-17"
FROM_DATE = "2026-11-17"


def _context(**overrides) -> person.PersonContext:
    ctx = person.PersonContext(
        full_name=NAME, employer_name=EMPLOYER, employer_domain="northwind.example",
        linkedin_url="https://www.linkedin.com/in/dana-okafor",
        anchors=[EMPLOYER, "northwind.example", "https://www.linkedin.com/in/dana-okafor"],
        linkedin_status="checked", identity_status=person.IDENTITY_CONFIRMED,
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _item(index: int) -> schema.SourceItem:
    return schema.SourceItem(
        item_id=f"r{index}", source="reddit", title=f"Post {index}", body="",
        url=f"https://reddit.example/r/{index}",
    )


def _candidate(index: int) -> schema.Candidate:
    return schema.Candidate(
        candidate_id=f"c{index}", item_id=f"r{index}", source="reddit", title=f"Post {index}",
        url=f"https://reddit.example/r/{index}", snippet="", subquery_labels=["primary"],
        native_ranks={}, local_relevance=0.5, freshness=50, engagement=None,
        source_quality=0.5, rrf_score=0.1, source_items=[_item(index)],
    )


def _result(url: str, title: str = f"{NAME} on freight planning", snippet: str = "") -> dict:
    return {"url": url, "title": title, "snippet": snippet or f"{NAME} talks freight."}


def _page(body: str, head: str = "") -> str:
    return f"<html><head>{head}</head><body>{body}</body></html>"


KEPT_BODY = (
    "<article><h1>Keynote speakers</h1><p>Dana Okafor, head of network planning at "
    "Northwind Freight, spoke about cold-chain capacity and port congestion.</p></article>"
)


class FakeWeb:
    """``grounding.web_search`` and ``exa_search`` stand-ins that record calls."""

    def __init__(self, results=None, *, error: Exception | None = None, artifact=None):
        self.results = results or {}
        self.error = error
        self.artifact = artifact
        self.calls: list[dict] = []

    def web_search(self, query, date_range, config, backend=None, **kwargs):
        self.calls.append({"query": query, "date_range": date_range, "backend": backend, **kwargs})
        if self.error is not None:
            raise self.error
        items = list(self.results.get(len(self.calls) - 1, self.results.get("all", [])))
        return items, dict(self.artifact or {"label": backend})

    def exa_search(self, query, date_range, api_key, count=5, **kwargs):
        self.calls.append({"query": query, "date_range": date_range, "backend": "exa", **kwargs})
        if self.error is not None:
            raise self.error
        return list(self.results.get("all", [])), {"label": "exa"}


@pytest.fixture
def web(monkeypatch):
    def install(fake: FakeWeb) -> FakeWeb:
        monkeypatch.setattr(grounding, "web_search", fake.web_search)
        monkeypatch.setattr(grounding, "exa_search", fake.exa_search)
        return fake
    return install


class FakeFetch:
    def __init__(self, pages: dict[str, str | None]):
        self.pages = pages
        self.calls: list[str] = []

    def __call__(self, url: str, deadline: float) -> str | None:
        self.calls.append(url)
        return self.pages.get(url)


def _read(ctx, fetch, *, config=None, deadline=None):
    return person_background.read_background(
        ctx, config=config if config is not None else {"BRAVE_API_KEY": "k"}, to_date=TO_DATE,
        deadline=deadline if deadline is not None else time.monotonic() + 15, fetch=fetch,
    )


def _render(ctx) -> str:
    report = schema.Report(
        topic=NAME, range_from=FROM_DATE, range_to=TO_DATE, generated_at="2026-12-17T00:00:00Z",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="local", planner_model="", rerank_model="",
        ),
        query_plan=schema.QueryPlan(
            intent="research", freshness_mode="balanced_recent", cluster_mode="topic",
            raw_topic=NAME, subqueries=[], source_weights={},
        ),
        clusters=[], ranked_candidates=[], items_by_source={}, errors_by_source={},
        artifacts={"person_profile": ctx.to_dict()},
    )
    return "\n".join(render._person_profile_block(report))


# -- when the lane runs --------------------------------------------------------

def test_a_thin_window_triggers_the_lane_and_a_full_one_does_not():
    ctx = _context()
    assert person_background.window_items([_candidate(i) for i in range(2)]) == 2
    assert person_background.should_run(ctx, 2) is True
    assert person_background.should_run(ctx, 7) is False


def test_uncertain_and_unchecked_identities_never_run_the_lane():
    assert person_background.should_run(_context(identity_status=person.IDENTITY_HEDGED), 0) is True
    assert person_background.should_run(_context(identity_status=person.IDENTITY_UNCERTAIN), 0) is False
    assert person_background.should_run(_context(identity_status=person.IDENTITY_NOT_CHECKED), 0) is False
    assert person_background.should_run(None, 0) is False


def test_window_items_counts_each_item_once():
    first = _candidate(1)
    second = _candidate(2)
    second.source_items.append(_item(1))
    assert person_background.window_items([first, second]) == 2


def test_the_allowance_is_the_earliest_of_its_own_budget_and_the_run_deadlines():
    now = time.monotonic()
    assert person_background.allowance_deadline({}, now + 100, now=now) == pytest.approx(now + 15)
    assert person_background.allowance_deadline({}, now + 6, now=now) == pytest.approx(now + 6)
    assert person_background.allowance_deadline(
        {"_research_deadline": now + 4}, now + 6, now=now,
    ) == pytest.approx(now + 4)


def test_an_exhausted_deadline_skips_the_lane_without_searching(web, capsys):
    fake = web(FakeWeb({"all": [_result("https://talks.example/dana")]}))
    fetch = FakeFetch({})
    result = _read(_context(), fetch, deadline=time.monotonic() + 1)

    assert result == {"status": "skipped, no time left", "pages": []}
    assert fake.calls == [] and fetch.calls == []
    assert "[Person] background: skipped, no time left" in capsys.readouterr().err


def test_an_explicit_backend_opt_out_is_honored(web, capsys):
    fake = web(FakeWeb({"all": [_result("https://talks.example/dana")]}))
    for config in (
        {"BRAVE_API_KEY": "k", "_web_backend_override": "none"},
        {"BRAVE_API_KEY": "k", "EXCLUDE_SOURCES": "grounding"},
    ):
        result = _read(_context(), FakeFetch({}), config=config)
        assert result["status"] == "skipped, web search off"
    assert fake.calls == []
    assert "[Person] background: skipped, web search off" in capsys.readouterr().err


def test_a_native_search_host_without_a_key_still_searches_keyless(web):
    fake = web(FakeWeb())
    _read(_context(), FakeFetch({}), config={"LAST30DAYS_NATIVE_SEARCH": "1"})
    assert fake.calls and {call["backend"] for call in fake.calls} == {"keyless"}


def test_searches_are_capped_and_not_limited_to_the_window(web):
    fake = web(FakeWeb())
    _read(_context(), FakeFetch({}))
    assert len(fake.calls) == 3
    assert {call["backend"] for call in fake.calls} == {"brave"}
    assert all(call["date_range"][0] <= "2000-01-01" for call in fake.calls)
    assert all(call["date_range"][1] == TO_DATE for call in fake.calls)
    queries = " | ".join(call["query"] for call in fake.calls)
    assert all(f'"{NAME}"' in call["query"] for call in fake.calls)
    for word in ("interview", "book", "appointed"):
        assert word in queries


def test_exa_searches_without_a_date_filter(web):
    fake = web(FakeWeb())
    _read(_context(), FakeFetch({}), config={"EXA_API_KEY": "k"})
    assert fake.calls and all(call["date_range"] is None for call in fake.calls)


def test_at_most_three_pages_are_read(web):
    urls = [f"https://site{i}.example/dana" for i in range(9)]
    web(FakeWeb({"all": [_result(url) for url in urls]}))
    fetch = FakeFetch({url: _page(KEPT_BODY) for url in urls})
    result = _read(_context(), fetch)
    assert len(fetch.calls) == 3
    assert len(result["pages"]) == 3


def test_a_result_that_does_not_name_the_person_is_not_read(web):
    url = "https://other.example/page"
    web(FakeWeb({"all": [_result(url, title="Freight news", snippet="Port congestion eases.")]}))
    fetch = FakeFetch({url: _page(KEPT_BODY)})
    assert _read(_context(), fetch)["pages"] == []
    assert fetch.calls == []


# -- which pages are kept ------------------------------------------------------

def test_name_and_anchor_in_one_passage_is_kept_with_its_metadata_date(web):
    url = "https://talks.example/dana"
    web(FakeWeb({"all": [_result(url)]}))
    head = '<meta property="article:published_time" content="2019-05-14T10:00:00Z">'
    result = _read(_context(), FakeFetch({url: _page(KEPT_BODY, head)}))

    assert result["status"] == "checked"
    [page] = result["pages"]
    assert page["url"] == url
    assert page["domain"] == "talks.example"
    assert page["date"] == "2019-05-14"
    assert "Northwind Freight" in page["snippet"] and NAME in page["snippet"]


def test_cutoff_excludes_later_pages_but_keeps_undated_and_boundary_pages(web):
    urls = [f"https://talks.example/{name}" for name in ("future", "undated", "boundary")]
    web(FakeWeb({"all": [_result(url) for url in urls]}))
    result = _read(_context(), FakeFetch({
        urls[0]: _page(KEPT_BODY, '<meta name="date" content="2031-01-01">'),
        urls[1]: _page(KEPT_BODY),
        urls[2]: _page(KEPT_BODY, f'<meta name="date" content="{TO_DATE}">'),
    }))
    assert {page["url"]: page["date"] for page in result["pages"]} == {
        urls[1]: "", urls[2]: TO_DATE,
    }


def test_cutoff_normalizes_timezone_offsets_to_utc(web):
    # 2026-12-17T23:30:00-05:00 is 2026-12-18T04:30:00Z (after TO_DATE=2026-12-17)
    # 2026-12-18T01:30:00+09:00 is 2026-12-17T16:30:00Z (on TO_DATE=2026-12-17)
    urls = [
        "https://talks.example/west-post-cutoff",
        "https://talks.example/east-in-window",
        "https://talks.example/compact-offset-post-cutoff",
    ]
    web(FakeWeb({"all": [_result(url) for url in urls]}))
    result = _read(_context(), FakeFetch({
        urls[0]: _page(KEPT_BODY, '<meta property="article:published_time" content="2026-12-17T23:30:00-05:00">'),
        urls[1]: _page(KEPT_BODY, '<meta property="article:published_time" content="2026-12-18T01:30:00+09:00">'),
        urls[2]: _page(
            KEPT_BODY,
            '<script type="application/ld+json">{"datePublished": "2026-12-17T23:30:00-0500"}</script>',
        ),
    }))
    assert {page["url"]: page["date"] for page in result["pages"]} == {
        urls[1]: TO_DATE,
    }


def test_json_ld_and_month_precision_dates_come_from_metadata_only():
    month = _page("", '<script type="application/ld+json">{"datePublished": "2018-03"}</script>')
    assert person_background.page_date(month) == "2018-03"
    text_only = _page("<p>Published on 2017-02-01 by Dana Okafor at Northwind Freight.</p>")
    assert person_background.page_date(text_only) == ""
    future = _page("", '<meta name="date" content="2031-01-01">')
    assert person_background.page_date(future, to_date=TO_DATE) == ""


def test_name_in_the_header_and_anchor_only_in_the_footer_is_dropped(web):
    url = "https://blog.example/post"
    web(FakeWeb({"all": [_result(url)]}))
    html = _page(
        "<header>Dana Okafor</header><main><p>Notes on warehouse robotics.</p></main>"
        "<footer>Copyright Northwind Freight</footer>"
    )
    assert _read(_context(), FakeFetch({url: html}))["pages"] == []


def test_name_and_anchor_far_apart_in_the_body_are_dropped():
    filler = "Warehouse robotics keep improving every quarter. " * 12
    text = f"Dana Okafor wrote this note. {filler} Northwind Freight sponsored the event."
    assert person_background.passage(text, NAME, [EMPLOYER]) == ""
    near = f"{filler} Dana Okafor of Northwind Freight joined the panel. {filler}"
    found = person_background.passage(near, NAME, [EMPLOYER])
    assert NAME in found and EMPLOYER in found and len(found) <= 400


def test_name_must_match_as_whole_words():
    assert person_background.passage("Dana Okaforson at Northwind Freight", NAME, [EMPLOYER]) == ""


def test_a_directory_listing_many_names_is_dropped(web):
    url = "https://directory.example/freight"
    web(FakeWeb({"all": [_result(url)]}))
    rows = "".join(
        f"<li>Person {i} Example, analyst, Northwind Freight</li>" for i in range(7)
    )
    html = _page(f"<ul>{rows}<li>Dana Okafor, planner, Northwind Freight</li></ul>")
    assert _read(_context(), FakeFetch({url: html}))["pages"] == []


def test_a_data_broker_page_naming_the_person_and_anchor_is_dropped(web):
    urls = ["https://www.spokeo.com/Dana-Okafor", "https://rocketreach.co/dana-okafor"]
    web(FakeWeb({"all": [_result(url) for url in urls]}))
    fetch = FakeFetch({url: _page(KEPT_BODY) for url in urls})
    assert _read(_context(), fetch)["pages"] == []
    assert fetch.calls == []


def test_snippets_are_sanitized_of_private_details(web):
    url = "https://talks.example/dana"
    web(FakeWeb({"all": [_result(url)]}))
    html = _page(
        "<p>Dana Okafor leads planning at Northwind Freight. Call 614-555-0142 to book her. "
        "She lives with her husband in the suburbs.</p>"
    )
    [page] = _read(_context(), FakeFetch({url: html}))["pages"]
    assert "614" not in page["snippet"] and "husband" not in page["snippet"]
    assert "Northwind Freight" in page["snippet"]


def test_titles_are_sanitized_of_contact_details(web):
    url = "https://talks.example/dana"
    web(FakeWeb({"all": [_result(url, title="Dana Okafor \u2014 614-555-0142")]}))
    [page] = _read(_context(), FakeFetch({url: _page(KEPT_BODY)}))["pages"]
    assert "614" not in page["title"]


def test_a_slow_search_never_holds_the_command_open_at_exit():
    script = (
        "import time\n"
        "from lib import person_background\n"
        "start = time.monotonic()\n"
        "out = person_background._within(time.monotonic() + 0.2, [lambda: time.sleep(30)], 'missing')\n"
        "assert out == ['missing'], out\n"
    )
    scripts_dir = Path(__file__).resolve().parents[1] / "skills" / "last30days" / "scripts"
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=scripts_dir, capture_output=True, text=True, timeout=20,
    )
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started < 10


# -- an unavailable backend ----------------------------------------------------

def test_a_throttled_backend_records_not_checked(web, capsys):
    web(FakeWeb(error=http.HTTPError("HTTP 429: Too Many Requests", status_code=429)))
    ctx = _context()
    ctx.background = _read(ctx, FakeFetch({}))

    assert ctx.background == {"status": "not checked", "pages": []}
    assert "[Person] background: not checked" in capsys.readouterr().err
    text = _render(ctx)
    assert "Older background: not checked" in text
    assert "nothing" not in text.lower() and "no background" not in text.lower()


def test_a_throttled_keyless_floor_records_not_checked(web):
    web(FakeWeb(artifact={
        "label": "keyless", "reason": "keyless-search-unavailable",
        "keyless_rungs": {"ddg": "throttled", "startpage": "blocked"},
    }))
    assert _read(_context(), FakeFetch({}), config={})["status"] == "not checked"


def test_a_keyless_floor_that_answered_empty_counts_as_checked(web):
    web(FakeWeb(artifact={
        "label": "keyless", "reason": "keyless-search-unavailable",
        "keyless_rungs": {"ddg": "empty", "startpage": "empty"},
    }))
    assert _read(_context(), FakeFetch({}), config={})["status"] == "checked"


def test_one_failed_query_of_three_is_partly_checked(web, monkeypatch):
    fake = web(FakeWeb())
    calls = {"n": 0}

    def flaky(query, date_range, config, backend=None, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise http.HTTPError("HTTP 503", status_code=503)
        return fake.web_search(query, date_range, config, backend=backend, **kwargs)

    monkeypatch.setattr(grounding, "web_search", flaky)
    assert _read(_context(), FakeFetch({}))["status"] == "partly checked"


# -- rendering -----------------------------------------------------------------

def test_dated_and_undated_pages_render_under_their_own_headings():
    ctx = _context(background={"status": "checked", "pages": [
        {"url": "https://talks.example/a", "domain": "talks.example", "title": "A keynote",
         "date": "2019-05-14", "snippet": "Dana Okafor of Northwind Freight spoke."},
        {"url": "https://news.example/b", "domain": "news.example", "title": "Joins board",
         "date": "2026-12-10", "snippet": "Dana Okafor joined Northwind Freight's board."},
        {"url": "https://books.example/c", "domain": "books.example", "title": "A book",
         "date": "", "snippet": "Dana Okafor, planner at Northwind Freight, wrote a guide."},
    ]})
    lines = _render(ctx).splitlines()
    dated = next(i for i, line in enumerate(lines) if line.startswith("- Older background, dated"))
    undated = next(i for i, line in enumerate(lines) if line.startswith("- Older background, undated"))
    assert lines[dated + 1].startswith("  - 2026-12-10 | Joins board")
    assert lines[dated + 2].startswith("  - 2019-05-14 | A keynote")
    assert undated == dated + 3
    undated_line = lines[undated + 1]
    assert undated_line.startswith("  - A book")
    assert not any(ch.isdigit() for ch in undated_line.split("|")[0])
    assert "https://books.example/c" in undated_line


def test_background_never_renders_for_an_uncertain_identity():
    ctx = _context(identity_status=person.IDENTITY_UNCERTAIN, background={"status": "checked", "pages": [
        {"url": "https://talks.example/a", "domain": "talks.example", "title": "A keynote",
         "date": "2019-05-14", "snippet": "Dana Okafor of Northwind Freight spoke."},
    ]})
    assert "Older background" not in _render(ctx)


def test_the_background_lands_in_the_serialized_context():
    ctx = _context(background={"status": "checked", "pages": []})
    assert ctx.to_dict()["background"] == {"status": "checked", "pages": []}
    assert person.PersonContext(full_name=NAME).to_dict()["background"] == {}


def test_a_backend_still_running_at_the_deadline_is_left_behind(web, monkeypatch):
    def slow(query, date_range, config, backend=None, **kwargs):
        time.sleep(1.5)
        return [_result("https://talks.example/dana")], {"label": backend}

    monkeypatch.setattr(person_background, "QUERY_ATTEMPT_SECONDS", 0.1)
    monkeypatch.setattr(grounding, "web_search", slow)
    started = time.monotonic()
    result = _read(_context(), FakeFetch({}), deadline=time.monotonic() + 0.3)
    assert result == {"status": "not checked", "pages": []}
    assert time.monotonic() - started < 1.2


def test_page_reads_stay_on_public_networks_within_the_deadline(monkeypatch):
    seen = {}

    def get_text(url, **kwargs):
        seen.update(kwargs, url=url)
        return "<html></html>"

    monkeypatch.setattr(http, "get_text", get_text)
    deadline = time.monotonic() + 2
    assert person_background._fetch_html("https://talks.example/dana", deadline) == "<html></html>"
    assert seen["public_only"] is True and seen["deadline_monotonic"] <= deadline + 0.01
    assert person_background._fetch_html("https://talks.example/dana", time.monotonic() - 1) is None


def test_a_page_that_breaks_the_reader_is_skipped_and_the_others_are_kept(web):
    deep_url, good_url = "https://deep.example/dana", "https://talks.example/dana"
    web(FakeWeb({"all": [_result(deep_url), _result(good_url)]}))
    deep = _page("<div>" * 3000 + KEPT_BODY + "</div>" * 3000)
    result = _read(_context(), FakeFetch({deep_url: deep, good_url: _page(KEPT_BODY)}))
    assert result["status"] == "checked"
    assert [page["url"] for page in result["pages"]] == [good_url]
