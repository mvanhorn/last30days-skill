"""The person's own LinkedIn posts in a person run.

Posts inside the window become ranked ``linkedin_profile`` items; older posts
(up to a year back) go to the Person Profile artifact only. These tests drive
``pipeline.run`` with the Deepline posts read faked at ``lib.http.request``
and every other source faked at ``_retrieve_stream``, and read the report.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from lib import dates, http, person, pipeline, render

NAME = "Dana Okafor"
PROFILE_URL = "https://www.linkedin.com/in/dana-okafor"
POSTS_TOOL = "harvestapi_get_profile_posts"
PLAN = {
    "intent": "research", "freshness_mode": "balanced_recent", "cluster_mode": "topic",
    "subqueries": [{"label": "primary", "search_query": NAME,
                    "ranking_query": f"What has {NAME} done lately?", "sources": ["reddit"]}],
}


def _days_ago(days: int) -> str:
    _, to_date = dates.get_date_range(30)
    return (date.fromisoformat(to_date) - timedelta(days=days)).isoformat()


def _context(**overrides) -> person.PersonContext:
    ctx = person.PersonContext(
        full_name=NAME, employer_name="Northwind Freight", employer_domain="northwind.example",
        linkedin_url=PROFILE_URL, anchors=["Northwind Freight", "northwind.example", PROFILE_URL],
        linkedin_status="checked", profile={"source": "deepline", "current_roles": []},
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _element(index: int, days: int, text: str, *, reshare: bool = False) -> dict:
    element = {
        "id": f"p{index}",
        "linkedinUrl": f"https://www.linkedin.com/posts/dana-okafor-{index}",
        "content": text,
        "postedAt": {"date": f"{_days_ago(days)}T09:00:00Z"},
        "author": {"name": NAME, "linkedinUrl": PROFILE_URL},
        "engagement": {"likes": 40 + index, "comments": 3, "shares": 1},
    }
    if reshare:
        element["repost"] = {"content": text}
    return element


def _posts_response(elements: list[dict]) -> dict:
    return {"status": "completed", "result": {"data": {"elements": elements, "pagination": {}}}}


def _fake_http(elements=None, *, error: http.HTTPError | None = None):
    calls: list[dict] = []

    def request(method, url, **kwargs):
        calls.append({"url": url, "payload": (kwargs.get("json_data") or {}).get("payload")})
        assert url.endswith(f"/{POSTS_TOOL}/execute"), url
        if error is not None:
            raise error
        return _posts_response(elements or [])

    return request, calls


def _run(config: dict, *, request=None, sources=("reddit",)):
    patches = [
        patch.object(pipeline, "_retrieve_stream", return_value=([], {})),
        patch.object(pipeline, "_retry_thin_sources"),
    ]
    if request is not None:
        patches.append(patch.object(http, "request", side_effect=request))
    for p in patches:
        p.start()
    try:
        return pipeline.run(
            topic=NAME, config=config, depth="quick", requested_sources=list(sources),
            web_backend="none", external_plan=PLAN,
        )
    finally:
        for p in reversed(patches):
            p.stop()


def test_in_window_posts_rank_and_older_posts_go_to_the_artifact_only():
    ctx = _context()
    request, calls = _fake_http([
        _element(1, 5, "Our cold-chain lanes cut dwell time by a third this quarter."),
        _element(2, 20, "Hiring two planners for the Rotterdam hub this month."),
        _element(3, 120, "Notes from the regional logistics meetup in the spring."),
    ])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    assert len(calls) == 1
    assert calls[0]["payload"]["scrapePostedLimit"] == "year"
    ranked_urls = {c.url for c in report.ranked_candidates}
    assert ranked_urls == {
        "https://www.linkedin.com/posts/dana-okafor-1",
        "https://www.linkedin.com/posts/dana-okafor-2",
    }
    items = report.items_by_source["linkedin_profile"]
    assert len(items) == 2
    assert all(item.metadata["identity_anchor"] is True for item in items)
    assert all(item.author == NAME for item in items)
    assert all(item.engagement.get("likes") for item in items)

    profile = report.artifacts["person_profile"]
    assert [post["url"] for post in profile["older_posts"]] == [
        "https://www.linkedin.com/posts/dana-okafor-3",
    ]
    assert profile["older_posts"][0]["date"] == _days_ago(120)
    assert profile["in_window_posts"] == 2
    assert profile["first_party_in_window"] == 2
    assert report.source_status["linkedin_profile"].items_returned == 2


def test_older_posts_are_newest_first_truncated_and_capped():
    ctx = _context()
    long_text = "Freight planning notes " * 40
    request, _ = _fake_http(
        [_element(i, 40 + 30 * i, long_text) for i in range(1, 9)]
        + [_element(20, 500, "Too old to show.")]
    )
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    older = report.artifacts["person_profile"]["older_posts"]
    assert len(older) == 6
    assert [post["date"] for post in older] == sorted((p["date"] for p in older), reverse=True)
    assert all(len(post["text"]) <= 301 for post in older)
    assert "Too old to show." not in {post["text"] for post in older}
    assert not report.items_by_source.get("linkedin_profile")


def test_reshares_carry_the_flag_and_render_as_reshares():
    ctx = _context()
    request, _ = _fake_http([
        _element(1, 3, "Northwind Freight opens a new cross-dock in Rotterdam.", reshare=True),
        _element(2, 60, "An older reshare about warehouse robotics.", reshare=True),
    ])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    [item] = report.items_by_source["linkedin_profile"]
    assert item.metadata["is_reshare"] is True
    assert report.artifacts["person_profile"]["older_posts"][0]["is_reshare"] is True
    rendered = render.render_compact(report)
    assert "Reshared: Northwind Freight opens a new cross-dock" in rendered


def test_a_post_another_member_wrote_counts_as_a_reshare():
    ctx = _context()
    other = _element(1, 3, "Episode 12 with Dana Okafor is out now.")
    other["author"] = {"name": "Lee Marsh", "linkedinUrl": "https://www.linkedin.com/in/lee-marsh",
                       "publicIdentifier": "lee-marsh"}
    own = _element(2, 5, "Our Rotterdam cross-dock is live.")
    own["author"]["publicIdentifier"] = "dana-okafor"
    request, _ = _fake_http([other, own])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    flags = {item.url: item.metadata["is_reshare"] for item in report.items_by_source["linkedin_profile"]}
    assert flags == {
        "https://www.linkedin.com/posts/dana-okafor-1": True,
        "https://www.linkedin.com/posts/dana-okafor-2": False,
    }


def test_posts_read_failure_is_recorded_and_the_run_completes():
    ctx = _context()
    request, _ = _fake_http(error=http.HTTPError("server error", status_code=500))
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    status = report.source_status["linkedin_profile"]
    assert status.state != "ok"
    assert status.items_returned == 0
    assert "linkedin_profile" in report.errors_by_source
    assert report.artifacts["person_profile"]["older_posts"] == []
    assert report.artifacts["person_profile"]["posts_read"] is False


def test_no_posts_in_window_records_no_results_without_a_keyword_backfill():
    ctx = _context()
    request, _ = _fake_http([_element(1, 90, "A quarter-old post about routing.")])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    assert report.source_status["linkedin_profile"].state == "no-results"
    assert not report.items_by_source.get("linkedin_profile")
    assert report.artifacts["person_profile"]["posts_read"] is True
    assert len(report.artifacts["person_profile"]["older_posts"]) == 1


def test_scrapecreators_profile_posts_feed_the_lane_without_a_paid_read():
    ctx = _context(profile={"source": "scrapecreators", "posts": [
        {"url": "https://www.linkedin.com/posts/dana-okafor-9", "date": _days_ago(4),
         "text": "Kicking off the winter peak plan with the dispatch team.", "is_reshare": False},
        {"url": "https://www.linkedin.com/posts/dana-okafor-8", "date": _days_ago(75),
         "text": "Summer recap from the freight desk.", "is_reshare": False},
    ]})

    def no_network(*_args, **_kwargs):
        raise AssertionError("no paid call expected")

    report = _run({"SCRAPECREATORS_API_KEY": "sc-key", "_person": ctx}, request=no_network)
    assert [i.url for i in report.items_by_source["linkedin_profile"]] == [
        "https://www.linkedin.com/posts/dana-okafor-9",
    ]
    assert len(report.artifacts["person_profile"]["older_posts"]) == 1


@pytest.mark.parametrize("config", [
    {"DEEPLINE_API_KEY": "test-key"},
    {"DEEPLINE_API_KEY": "test-key", "_person": _context(linkedin_status="no key")},
    {"DEEPLINE_API_KEY": "test-key", "_person": _context(linkedin_url="")},
    {"_person": _context()},
])
def test_source_unavailable_without_a_person_run_an_anchored_profile_and_a_key(config):
    assert "linkedin_profile" not in pipeline.available_sources(config)


def test_source_available_for_an_anchored_person_run_with_a_key():
    assert "linkedin_profile" in pipeline.available_sources(
        {"DEEPLINE_API_KEY": "test-key", "_person": _context()}
    )


def test_non_person_run_reads_no_posts_and_carries_no_person_profile():
    def no_network(*_args, **_kwargs):
        raise AssertionError("no posts read expected")

    report = _run({"DEEPLINE_API_KEY": "test-key"}, request=no_network)
    assert "linkedin_profile" not in report.source_status
    assert "person_profile" not in report.artifacts


def test_person_run_without_a_linkedin_check_still_carries_the_person_profile():
    ctx = _context(linkedin_status="no key", linkedin_url="", profile={})
    report = _run({"_person": ctx})
    profile = report.artifacts["person_profile"]
    assert profile["full_name"] == NAME
    assert profile["linkedin_status"] == "no key"
    assert profile["in_window_posts"] == 0
    assert "linkedin_profile" not in report.source_status


def test_a_failed_second_page_keeps_page_one_and_marks_the_read_incomplete():
    ctx = _context()
    calls: list[str] = []

    def request(method, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            page = _posts_response([_element(1, 3, "Kicking off the winter peak plan.")])
            page["result"]["data"]["pagination"] = {"paginationToken": "page-2"}
            return page
        raise http.HTTPError("server error", status_code=500)

    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    assert len(calls) >= 2
    assert len(report.items_by_source["linkedin_profile"]) == 1
    profile = report.artifacts["person_profile"]
    assert profile["posts_read"] is False
    assert profile["in_window_posts"] == 1


# -- treg ------------------------------------------------------------------------

TREG_URL = "https://www.linkedin.com/in/dana-okafor-nwf"
TREG_POSTS = "https://treg.to/call/treg.linkedin.user.posts"
TREG_KEY = {"TREG_API_KEY": "treg-test-token"}
# Days ago for each fixture post, in fixture order: three in the window (the
# second a reshare of another member's post), seven older, one past a year.
FIXTURE_DAYS = [5, 12, 20, 40, 70, 100, 130, 160, 190, 220, 500]
STORED_POSTS = [
    {"url": "https://www.linkedin.com/posts/dana-okafor-nwf-stored-1", "date": _days_ago(4),
     "text": "Kicking off the winter peak plan with the dispatch team.", "is_reshare": False},
    {"url": "https://www.linkedin.com/posts/dana-okafor-nwf-stored-2", "date": _days_ago(75),
     "text": "Summer recap from the freight desk.", "is_reshare": False},
]


def _treg_posts_body() -> dict:
    """The fictional routed treg posts fixture, re-dated relative to today."""
    body = json.loads(
        (Path(__file__).parent / "fixtures" / "treg" / "posts_dana_okafor.json").read_text(encoding="utf-8")
    )
    for element, days in zip(body["raw"]["elements"], FIXTURE_DAYS, strict=True):
        day = _days_ago(days)
        element["postedAt"]["date"] = f"{day}T09:00:00.000Z"
        element["postedAt"]["timestamp"] = int(
            datetime.fromisoformat(f"{day}T09:00:00+00:00").timestamp() * 1000
        )
    return body


def _treg_context(**overrides) -> person.PersonContext:
    ctx = _context(
        linkedin_url=TREG_URL, anchors=["Northwind Freight", TREG_URL],
        match_basis=["LinkedIn URL supplied by user"],
        profile={"source": "treg", "current_roles": []},
    )
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _treg_http(*, error: http.HTTPError | None = None, body: dict | None = None):
    calls: list[dict] = []

    def request(method, url, **kwargs):
        calls.append({"url": url, "json": kwargs.get("json_data"), "headers": kwargs.get("headers")})
        assert url == TREG_POSTS, url
        if error is not None:
            raise error
        return body if body is not None else _treg_posts_body()

    return request, calls


def test_treg_reads_posts_first_even_when_the_profile_read_stored_posts():
    ctx = _treg_context(profile={"source": "scrapecreators", "posts": list(STORED_POSTS)})
    config = {**TREG_KEY, "SCRAPECREATORS_API_KEY": "sc-key", "DEEPLINE_API_KEY": "dl-key", "_person": ctx}
    assert pipeline._person_posts_mode(config) == "treg"


def test_treg_posts_rank_in_window_and_older_posts_go_to_the_profile_block():
    ctx = _treg_context()
    request, calls = _treg_http()
    report = _run({**TREG_KEY, "_person": ctx}, request=request)

    assert len(calls) == 1
    assert calls[0]["json"] == {"linkedin_handle": "dana-okafor-nwf"}
    assert calls[0]["headers"]["X-Treg-Route-Prefer"] == "harvestapi"
    items = report.items_by_source["linkedin_profile"]
    assert len(items) == 3
    assert all(item.author == NAME for item in items)
    for item in items:
        assert {"likes", "comments", "shares"} <= set(item.engagement)
        assert item.engagement["likes"] >= 40
    reshares = [item for item in items if item.metadata["is_reshare"]]
    assert [item.url for item in reshares] == [
        "https://www.linkedin.com/posts/lee-marsh-podcasts_episode-12-activity-7400000000000000001-EfGh",
    ]

    profile = report.artifacts["person_profile"]
    older = profile["older_posts"]
    assert len(older) == pipeline.PERSON_OLDER_POSTS_MAX
    assert [post["date"] for post in older] == [_days_ago(days) for days in FIXTURE_DAYS[3:9]]
    assert profile["posts_read"] is True
    assert profile["in_window_posts"] == 3
    assert report.source_status["linkedin_profile"].items_returned == 3


def test_treg_out_of_credits_without_stored_posts_is_payment_required():
    ctx = _treg_context()
    request, _ = _treg_http(error=http.HTTPError("HTTP 402", status_code=402))
    report = _run({**TREG_KEY, "_person": ctx}, request=request)

    status = report.source_status["linkedin_profile"]
    assert status.state == "payment-required"
    assert "treg" in status.detail
    assert report.artifacts["person_profile"]["posts_read"] is False


def test_treg_timeout_is_a_timeout_outcome():
    ctx = _treg_context()
    request, calls = _treg_http(error=http.HTTPError("timed out", outcome_state="timeout"))
    report = _run({**TREG_KEY, "_person": ctx}, request=request)

    assert len(calls) == 1
    assert report.source_status["linkedin_profile"].state == "timeout"


def test_treg_failure_falls_back_to_the_stored_posts_and_says_so():
    ctx = _treg_context(profile={"source": "scrapecreators", "posts": list(STORED_POSTS)})
    request, calls = _treg_http(error=http.HTTPError("HTTP 402", status_code=402))
    report = _run({**TREG_KEY, "SCRAPECREATORS_API_KEY": "sc-key", "_person": ctx}, request=request)

    assert len(calls) == 1
    assert [i.url for i in report.items_by_source["linkedin_profile"]] == [STORED_POSTS[0]["url"]]
    status = report.source_status["linkedin_profile"]
    assert status.state == "ok"
    assert "treg" in status.detail and "out of credits" in status.detail
    assert report.artifacts["person_profile"]["posts_read"] is True
    assert len(report.artifacts["person_profile"]["older_posts"]) == 1


def test_deepline_keeps_the_posts_lane_without_a_treg_key():
    assert pipeline._person_posts_mode({"DEEPLINE_API_KEY": "dl-key", "_person": _treg_context()}) == "deepline"


@pytest.mark.parametrize("disclosure", [None, "declined", "maybe"])
def test_treg_posts_need_consent(disclosure):
    # A looked-up profile, LinkedIn not opted in, disclosure not accepted:
    # Deepline keeps the posts read (v4.10.0 behavior).
    config = {**TREG_KEY, "DEEPLINE_API_KEY": "dl-key", "_person": _context()}
    if disclosure:
        config["TREG_DISCLOSURE"] = disclosure
    assert pipeline._person_posts_mode(config) == "deepline"


def test_accepted_treg_reads_posts_first_with_a_deepline_key():
    config = {
        **TREG_KEY, "TREG_DISCLOSURE": "accepted", "DEEPLINE_API_KEY": "dl-key",
        "_person": _context(),
    }
    assert pipeline._person_posts_mode(config) == "treg"
    assert pipeline.PERSON_POSTS_SOURCE in pipeline.available_sources(config, None)


@pytest.mark.parametrize("config", [
    {**TREG_KEY, "DEEPLINE_API_KEY": "dl-key", "_person": _treg_context()},
    {**TREG_KEY, "TREG_DISCLOSURE": "accepted", "_person": _treg_context()},
    {"DEEPLINE_API_KEY": "dl-key", "_person": _context()},
    {"SCRAPECREATORS_API_KEY": "sc-key", "_person": _treg_context(
        profile={"source": "scrapecreators", "posts": list(STORED_POSTS)},
    )},
])
def test_excluded_linkedin_reads_no_posts_on_any_backend(config):
    config = {**config, "EXCLUDE_SOURCES": "linkedin"}
    assert pipeline._person_posts_mode(config) is None
    assert pipeline.PERSON_POSTS_SOURCE not in pipeline.available_sources(config, ["linkedin"])


def test_excluded_linkedin_makes_no_posts_call():
    request, calls = _treg_http()
    report = _run(
        {**TREG_KEY, "TREG_DISCLOSURE": "accepted", "DEEPLINE_API_KEY": "dl-key",
         "EXCLUDE_SOURCES": "linkedin", "_person": _treg_context()},
        request=request,
    )
    assert calls == []
    assert "linkedin_profile" not in report.source_status


def test_opted_in_looked_up_profile_reads_posts_through_treg():
    config = {**TREG_KEY, "INCLUDE_SOURCES": "linkedin", "_person": _context()}
    assert pipeline._person_posts_mode(config) == "treg"
    assert pipeline._person_posts_mode({**TREG_KEY, "_person": _context()}, ["linkedin"]) == "treg"


# -- authored feed posts ---------------------------------------------------------


def _window() -> tuple[str, str]:
    return dates.get_date_range(30)


def _feed_post(day: str, slug: str) -> dict:
    return {"date": day, "url": f"https://danaokafor.example/posts/{slug}", "title": slug, "feed": "Notes"}


def test_a_feed_post_inside_the_window_lifts_the_first_party_count_to_three():
    from_date, _to_date = _window()
    day_before = (date.fromisoformat(from_date) - timedelta(days=1)).isoformat()
    ctx = _context(feed_posts=[
        _feed_post(from_date, "inside"),
        _feed_post(day_before, "before"),
    ])
    request, _ = _fake_http([
        _element(1, 5, "Our cold-chain lanes cut dwell time by a third this quarter."),
        _element(2, 20, "Hiring two planners for the Rotterdam hub this month."),
        _element(3, 120, "Notes from the regional logistics meetup in the spring."),
    ])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    profile = report.artifacts["person_profile"]
    # The LinkedIn merge sets older_posts; it leaves the feed posts alone.
    assert [post["url"] for post in profile["older_posts"]] == ["https://www.linkedin.com/posts/dana-okafor-3"]
    assert [(post["url"].rsplit("/", 1)[-1], post["in_window"]) for post in profile["feed_posts"]] == [
        ("inside", True), ("before", False),
    ]
    assert profile["in_window_posts"] == 2
    assert profile["first_party_in_window"] == 3
    rendered = render.render_compact(report)
    assert "Older activity on LinkedIn" not in rendered


def test_without_the_feed_post_the_count_stays_at_two_and_older_activity_shows():
    from_date, _to_date = _window()
    day_before = (date.fromisoformat(from_date) - timedelta(days=1)).isoformat()
    ctx = _context(feed_posts=[_feed_post(day_before, "before")])
    request, _ = _fake_http([
        _element(1, 5, "Our cold-chain lanes cut dwell time by a third this quarter."),
        _element(2, 20, "Hiring two planners for the Rotterdam hub this month."),
        _element(3, 120, "Notes from the regional logistics meetup in the spring."),
    ])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    assert report.artifacts["person_profile"]["first_party_in_window"] == 2
    assert "Older activity on LinkedIn" in render.render_compact(report)


def test_feed_posts_are_deduped_by_url_against_each_other_and_the_linkedin_posts():
    _from_date, to_date = _window()
    linkedin_url = "https://www.linkedin.com/posts/dana-okafor-1"
    ctx = _context(feed_posts=[
        _feed_post(to_date, "same"),
        _feed_post(to_date, "same"),
        {"date": to_date, "url": linkedin_url, "title": "cross-posted", "feed": "Notes"},
    ])
    request, _ = _fake_http([_element(1, 5, "Our cold-chain lanes cut dwell time by a third this quarter.")])
    report = _run({"DEEPLINE_API_KEY": "test-key", "_person": ctx}, request=request)

    profile = report.artifacts["person_profile"]
    assert [post["url"] for post in profile["feed_posts"]] == ["https://danaokafor.example/posts/same"]
    assert profile["first_party_in_window"] == 2


def test_feed_posts_count_without_any_linkedin_read():
    _from_date, to_date = _window()
    ctx = _context(linkedin_status="no key", linkedin_url="", profile={},
                   feed_posts=[_feed_post(to_date, "fresh")])
    report = _run({"_person": ctx})

    profile = report.artifacts["person_profile"]
    assert profile["feed_posts"][0]["in_window"] is True
    assert profile["first_party_in_window"] == 1


# treg's answer when every provider found no posts on the profile.
TREG_POSTS_MISS = {
    "output": {"posts": [], "next_cursor": None, "has_more": None},
    "raw": None,
    "_treg": {"served_by": None, "outcome": "miss", "charged_micro": 1000},
}


def test_treg_miss_is_a_finished_read_with_no_posts():
    ctx = _treg_context()
    request, calls = _treg_http(body=TREG_POSTS_MISS)
    report = _run({**TREG_KEY, "_person": ctx}, request=request)

    assert len(calls) == 1
    status = report.source_status["linkedin_profile"]
    assert status.state == "no-results"
    assert "failed" not in (status.detail or "")
    assert report.artifacts["person_profile"]["posts_read"] is True
    assert report.items_by_source.get("linkedin_profile", []) == []


@pytest.mark.parametrize("body", [
    TREG_POSTS_MISS,
    {"output": {}, "raw": {"elements": []}, "_treg": {"provider": "harvestapi", "charged_micro": 1000}},
], ids=["miss", "empty-hit"])
def test_treg_no_posts_falls_back_to_the_stored_posts(body):
    ctx = _treg_context(profile={"source": "scrapecreators", "posts": list(STORED_POSTS)})
    request, _ = _treg_http(body=body)
    report = _run({**TREG_KEY, "SCRAPECREATORS_API_KEY": "sc-key", "_person": ctx}, request=request)

    assert [i.url for i in report.items_by_source["linkedin_profile"]] == [STORED_POSTS[0]["url"]]
    status = report.source_status["linkedin_profile"]
    assert status.state == "ok"
    assert "treg found no posts" in status.detail
    assert report.artifacts["person_profile"]["posts_read"] is True
