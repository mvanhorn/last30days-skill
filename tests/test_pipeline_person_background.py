"""The background lane through ``pipeline.run``.

Every source stream is faked at ``_retrieve_stream``, the background web
backend at ``grounding.web_search`` and its page reads at
``person_background._fetch_html``. The report's artifact, ranked candidates
and rendered Person Profile are what is checked.
"""

from __future__ import annotations

import time
from unittest.mock import patch

from lib import dates, grounding, person, person_background, pipeline, render

NAME = "Dana Okafor"
PLAN = {
    "intent": "research", "freshness_mode": "balanced_recent", "cluster_mode": "topic",
    "subqueries": [{"label": "primary", "search_query": NAME,
                    "ranking_query": f"What has {NAME} done lately?", "sources": ["grounding"]}],
}
TALK_URL = "https://talks.example/2019/dana-okafor-keynote"
BOOK_URL = "https://books.example/dana-okafor"
TALK_HTML = (
    '<html><head><meta property="article:published_time" content="2019-05-14T10:00:00Z">'
    "</head><body><article><p>Dana Okafor, head of network planning at Northwind Freight, "
    "spoke about cold-chain capacity.</p></article></body></html>"
)
BOOK_HTML = (
    "<html><body><p>A field guide to freight planning by Dana Okafor, who leads planning "
    "at Northwind Freight.</p></body></html>"
)


def _context(**overrides) -> person.PersonContext:
    ctx = person.PersonContext(
        full_name=NAME, employer_name="Northwind Freight", employer_domain="northwind.example",
        anchors=["Northwind Freight", "northwind.example"], linkedin_status="no key",
        identity_status=person.IDENTITY_CONFIRMED,
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


_TOPICS = (
    "opens a cold-chain hub in Rotterdam", "testifies on port congestion",
    "hires forty rail planners", "pilots electric drayage trucks",
    "signs a grain contract with Ukrainian growers", "wins a safety award in Ohio",
    "cuts dwell time at the Savannah terminal",
)


def _news(index: int) -> dict:
    topic = _TOPICS[index % len(_TOPICS)]
    return {
        "title": f"Northwind Freight {topic}",
        "snippet": f"Dana Okafor of Northwind Freight said the company {topic}.",
        "url": f"https://news.example/freight/{index}",
        "date": dates.get_date_range(5)[0], "relevance": 0.9,
    }


class FakeBackground:
    def __init__(self):
        self.searches: list[str] = []
        self.reads: list[str] = []

    def web_search(self, query, date_range, config, backend=None, **kwargs):
        self.searches.append(query)
        return [
            {"url": TALK_URL, "title": f"{NAME} keynote", "snippet": f"{NAME} on freight."},
            {"url": BOOK_URL, "title": f"A guide by {NAME}", "snippet": f"{NAME} wrote it."},
        ], {"label": backend}

    def fetch(self, url, deadline):
        self.reads.append(url)
        return {TALK_URL: TALK_HTML, BOOK_URL: BOOK_HTML}.get(url)


def _run(ctx, window_items=(), config=None):
    fake = FakeBackground()

    def retrieve(*_args, source=None, **_kwargs):
        return (list(window_items), {}) if source == "grounding" else ([], {})

    run_config = {"BRAVE_API_KEY": "k", "_person": ctx, **(config or {})}
    with patch.object(pipeline, "_retrieve_stream", side_effect=retrieve), \
            patch.object(pipeline, "_retry_thin_sources"), \
            patch.object(grounding, "web_search", side_effect=fake.web_search), \
            patch.object(person_background, "_fetch_html", side_effect=fake.fetch):
        report = pipeline.run(
            topic=NAME, config=run_config, depth="quick", requested_sources=["grounding"],
            web_backend="brave", external_plan=PLAN,
        )
    return report, fake


def test_a_quiet_confirmed_person_gets_background_in_the_artifact_and_render_only():
    report, fake = _run(_context(), [_news(1), _news(2)])

    assert len(fake.searches) == 3
    background = report.artifacts["person_profile"]["background"]
    assert background["status"] == "checked"
    by_url = {page["url"]: page for page in background["pages"]}
    assert set(by_url) == {TALK_URL, BOOK_URL}
    assert by_url[TALK_URL]["date"] == "2019-05-14"
    assert by_url[BOOK_URL]["date"] == ""

    ranked = {c.url for c in report.ranked_candidates}
    assert ranked == {"https://news.example/freight/1", "https://news.example/freight/2"}
    url_by_id = {c.candidate_id: c.url for c in report.ranked_candidates}
    clustered = {url_by_id[cid] for cluster in report.clusters for cid in cluster.candidate_ids}
    assert clustered and TALK_URL not in clustered and BOOK_URL not in clustered
    assert TALK_URL not in {i.url for items in report.items_by_source.values() for i in items}

    block = "\n".join(render._person_profile_block(report))
    assert "- Older background, dated" in block and "2019-05-14 |" in block
    assert "- Older background, undated" in block and BOOK_URL in block


def test_a_full_window_does_not_run_the_lane():
    report, fake = _run(_context(), [_news(i) for i in range(7)])
    assert fake.searches == [] and fake.reads == []
    assert report.artifacts["person_profile"]["background"] == {}
    assert "Older background" not in "\n".join(render._person_profile_block(report))


def test_an_uncertain_identity_with_an_empty_window_does_not_run_the_lane():
    report, fake = _run(_context(identity_status=person.IDENTITY_UNCERTAIN))
    assert fake.searches == [] and fake.reads == []
    assert report.artifacts["person_profile"]["background"] == {}


def test_a_likely_match_with_an_empty_window_runs_the_lane():
    _report, fake = _run(_context(identity_status=person.IDENTITY_HEDGED))
    assert fake.searches


def test_no_time_left_at_finalization_skips_the_lane(capsys):
    report, fake = _run(_context(), config={"_finalization_deadline": time.monotonic() + 1})
    assert fake.searches == []
    assert report.artifacts["person_profile"]["background"] == {
        "status": "skipped, no time left", "pages": [],
    }
    assert "[Person] background: skipped, no time left" in capsys.readouterr().err
    assert "Older background: not checked, no time was left." in "\n".join(
        render._person_profile_block(report)
    )


def test_a_background_lane_error_degrades_to_not_checked(capsys):
    with patch.object(person_background, "read_background", side_effect=RecursionError("deep")):
        report, _fake = _run(_context(), [_news(1), _news(2)])
    assert report.artifacts["person_profile"]["background"] == {"status": "not checked", "pages": []}
    assert "RecursionError" in capsys.readouterr().err
