"""Named Instagram feed discovery, paid request boundaries and report semantics."""
import json
import threading

import pytest

import last30days as cli
from lib import dedupe, env, health, http, instagram, normalize, pipeline, schema

WINDOW = ("2026-08-01", "2026-08-31")


def post(code, media_type, taken_at="2026-08-12", **fields):
    return {
        "id": f"{code}_owner", "code": code, "media_type": media_type, "taken_at": taken_at,
        "caption": {"text": "Coffee roasting at home"}, "user": {"username": "roaster"},
        "like_count": "12", "comment_count": 3, **fields,
    }


def stream(config, creators):
    return pipeline._retrieve_stream(
        topic="coffee", subquery=schema.SubQuery(label="coffee", search_query="coffee",
            ranking_query="coffee", sources=["instagram"], weight=1.0),
        source="instagram", config=config, depth="quick", date_range=WINDOW,
        runtime=schema.ProviderRuntime("local", "fixture", "fixture"), mock=False,
        ig_creators=creators, ig_creator_feed=True,
    )


def test_only_named_pages_and_dated_videos_spend_credits(monkeypatch):
    photo = post("Photo123", 1, "2026-07-31T23:30:00-01:00", play_count=700)
    carousel = post("Album123", "8", "2026-08-31", carousel_media_count=3, play_count=900)
    reel = post("Reel123", 2, product_type="clips", play_count="51")
    video = post("Video123", 2, product_type="feed", play_count=6)
    rows = [post("PinnedOld", 2, "2025-01-01"), post("NextMonth", 2, "2026-08-31T23:30:00-01:00"),
            post("Undated", 2, None), post("Malformed", 2, "2026-08-xx"), post("bad URL", 1),
            post("Unknown", 4), None, photo, carousel, reel, video]
    calls = []

    def get(url, *, params, **kwargs):
        if url.endswith("/user/posts"):
            calls.append(("page", params["handle"]))
            return {"success": True, "items": rows if params["handle"] == "roaster" else [dict(reel, id="other")],
                    "more_available": True, "next_max_id": "ignored"}
        assert url.endswith("/media/transcript")
        calls.append(("transcript", params["url"]))
        return {"transcripts": [{"text": "Spoken words about coffee"}]}

    monkeypatch.setattr(http, "get", get)
    result = instagram.search_creator_feed("coffee", ["@Roaster", "ROASTER", "collab"], *WINDOW, "quick", "fixture")
    items = {row["video_id"]: row for row in result["items"]}
    assert set(items) == {"Photo123", "Album123", "Reel123", "Video123"}
    assert calls == [
        ("page", "roaster"), ("page", "collab"),
        ("transcript", "https://www.instagram.com/reel/Reel123/"),
        ("transcript", "https://www.instagram.com/p/Video123/"),
    ]
    assert items["Photo123"]["date"] == WINDOW[0]
    assert items["Album123"]["engagement"] == {"likes": 12, "comments": 3, "views": None}
    assert items["Album123"]["url"] == "https://www.instagram.com/p/Album123/"
    normalized = normalize.normalize_source_items("instagram", result["items"], *WINDOW)
    by_kind = {item.metadata["instagram_media_type"]: item for item in normalized}
    assert by_kind["carousel"].metadata["carousel_media_count"] == 3
    assert not by_kind["photo"].metadata["spoken_caption"]
    assert by_kind["reel"].metadata["spoken_caption"]
    assert by_kind["photo"].body == "Coffee roasting at home"


@pytest.mark.parametrize("token", [None, env.PROXY_SENTINEL])
def test_unconfigured_feed_reports_its_requirement_without_network(monkeypatch, token):
    monkeypatch.setattr(http, "get", lambda *args, **kwargs: pytest.fail("unexpected request"))
    items, artifact = stream({"SCRAPECREATORS_API_KEY": token}, ["roaster"])
    assert not items
    outcome = artifact["_source_outcome"]
    assert outcome["state"] == health.SKIPPED_UNCONFIGURED
    assert not outcome["attempted"]
    assert "direct SCRAPECREATORS_API_KEY" in outcome["detail"]


def test_keyless_install_can_report_the_explicit_feed_in_the_final_report(monkeypatch):
    monkeypatch.setattr(pipeline, "available_sources", lambda *args, **kwargs: ["reddit"])
    monkeypatch.setattr(http, "get", lambda *args, **kwargs: pytest.fail("unexpected request"))
    plan = {
        "intent": "concept", "freshness_mode": "recent", "cluster_mode": "none",
        "subqueries": [{"label": "primary", "search_query": "coffee",
                        "ranking_query": "coffee", "sources": ["instagram"]}],
    }
    report = pipeline.run(
        topic="coffee", config={"LAST30DAYS_REASONING_PROVIDER": "local"}, depth="quick",
        requested_sources=["instagram"], external_plan=plan, ig_creators=["roaster"],
        ig_creator_feed=True, web_backend="none",
    )
    outcome = report.source_status["instagram"]
    assert outcome.state == health.SKIPPED_UNCONFIGURED and not outcome.attempted
    assert "direct SCRAPECREATORS_API_KEY" in outcome.detail


@pytest.mark.parametrize("excluded", [False, True])
def test_host_plan_keyless_feed_respects_explicit_exclusion(monkeypatch, excluded):
    monkeypatch.setattr(pipeline, "available_sources", lambda *args, **kwargs: ["reddit"])
    monkeypatch.setattr(pipeline, "_retrieve_stream", lambda *args, **kwargs: ([], {}))
    monkeypatch.setattr(http, "get", lambda *args, **kwargs: pytest.fail("unexpected request"))
    plan = {
        "intent": "concept", "freshness_mode": "recent", "cluster_mode": "none",
        "subqueries": [{"label": "primary", "search_query": "coffee",
                        "ranking_query": "coffee", "sources": ["reddit"]}],
    }
    config = {"LAST30DAYS_REASONING_PROVIDER": "local"}
    if excluded:
        config["EXCLUDE_SOURCES"] = "instagram"
    report = pipeline.run(
        topic="coffee", config=config, depth="quick", external_plan=plan,
        ig_creators=["roaster"], ig_creator_feed=True, web_backend="none",
    )
    if excluded:
        assert "instagram" not in report.source_status
    else:
        outcome = report.source_status["instagram"]
        assert outcome.state == health.SKIPPED_UNCONFIGURED and not outcome.attempted
        assert "direct SCRAPECREATORS_API_KEY" in outcome.detail


@pytest.mark.parametrize(("code", "message"), [(404, "Profile is private"), (403, "Profile is age restricted")])
def test_account_availability_is_reported_and_the_page_is_reused(monkeypatch, code, message):
    calls = []

    def get(url, *, params, **kwargs):
        calls.append(params["handle"])
        if params["handle"] == "private":
            http._raise(http.HTTPError("Unavailable", status_code=code, body=json.dumps({"message": message})))
        return {"items": [post("Photo123", 1)]}

    monkeypatch.setattr(http, "get", get)
    config = {"SCRAPECREATORS_API_KEY": "fixture", "EXCLUDE_SOURCES": "instagram_comments"}
    for _ in range(2):
        items, artifact = stream(config, ["private", "roaster"])
        assert [item["video_id"] for item in items] == ["Photo123"]
        assert artifact["_source_outcome"]["state"] == health.PARTIAL
        assert f"@private ({message})" in artifact["_source_outcome"]["detail"]
    assert calls == ["private", "roaster"]
    empty, artifact = stream(config, ["private"])
    assert not empty
    assert artifact["_source_outcome"]["state"] == health.UNREACHABLE


@pytest.mark.parametrize(("code", "state"), [(401, health.AUTH_FAILED), (402, health.PAYMENT_REQUIRED),
                                              (429, health.RATE_LIMITED)])
def test_provider_failure_stops_all_remaining_lookups(monkeypatch, code, state):
    calls = []

    def get(url, *, params, **kwargs):
        assert url.endswith("/user/posts")
        calls.append(params["handle"])
        if params["handle"] == "first":
            return {"items": [post("Reel123", 2, product_type="clips")]}
        http._raise(http.HTTPError("Request refused", status_code=code))

    monkeypatch.setattr(http, "get", get)
    config = {"SCRAPECREATORS_API_KEY": "fixture", "INCLUDE_SOURCES": "instagram,instagram_comments"}
    for _ in range(2):
        items, artifact = stream(config, ["first", "second", "third"])
        assert len(items) == 1
        assert artifact["_source_outcome"]["state"] == health.PARTIAL
        assert state in artifact["_source_outcome"]["detail"]
    assert calls == ["first", "second"]
    items, artifact = stream(config, ["second", "third"])
    assert not items
    assert artifact["_source_outcome"]["state"] == state
    assert calls[-1:] == ["second"]


def test_distinct_creator_posts_with_the_same_caption_keep_their_permalinks():
    rows = [
        instagram._parse_creator_post(post(code, kind), "coffee", *WINDOW)
        for code, kind in [("Photo123", 1), ("Album123", 8), ("Photo123", 1)]
    ]
    items = normalize.normalize_source_items("instagram", rows, *WINDOW)
    assert [item.url for item in dedupe.dedupe_items(items)] == [
        "https://www.instagram.com/p/Photo123/", "https://www.instagram.com/p/Album123/",
    ]


def test_feed_stops_at_cancellation_and_preserves_the_page(monkeypatch):
    event = threading.Event()
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        event.set()
        return {"items": [post("Reel123", 2, product_type="clips")]}

    monkeypatch.setattr(http, "get", get)
    result = instagram.search_creator_feed("coffee", ["first", "second"], *WINDOW, "quick", "fixture", cancel=event)
    assert len(calls) == 1 and calls[0].endswith("/user/posts")
    assert result["_error_state"] == health.PARTIAL
    assert len(result["items"]) == 1


def test_feed_comments_apply_the_window_before_the_top_five(monkeypatch):
    def get(url, **kwargs):
        if url.endswith("/user/posts"):
            return {"items": [post("Photo123", 1)]}
        assert url.endswith("/post/comments")
        outside = {"text": "Later reaction", "created_at": "2026-08-31T23:00:00-04:00", "comment_like_count": 90}
        return {"comments": [outside] * 6 + [None, {"text": "Unknown date", "comment_like_count": 80},
                {"text": "From this window", "created_at": "2026-07-31T23:30:00-02:00", "comment_like_count": 1}]}

    monkeypatch.setattr(http, "get", get)
    items, _ = stream({"SCRAPECREATORS_API_KEY": "fixture", "INCLUDE_SOURCES": "instagram,instagram_comments"}, ["roaster"])
    assert [comment["text"] for comment in items[0]["top_comments"]] == ["From this window"]
    assert items[0]["top_comments"][0]["date"] == WINDOW[0]


def test_keyword_comments_apply_the_utc_cutoff_before_the_top_five(monkeypatch):
    reel = {
        "id": "Reel123", "url": "https://www.instagram.com/reel/Reel123/",
        "taken_at": "2026-08-12", "text": "Coffee", "video_play_count": 10,
    }
    later = {"text": "Later reaction", "created_at": "2026-08-31T23:00:00-04:00", "comment_like_count": 90}
    comments = [later] * 5 + [
        {"text": "On cutoff", "created_at": "2026-09-01T01:00:00+02:00", "comment_like_count": 10},
        {"text": "Undated", "comment_like_count": 5},
    ]

    def get(url, *, params=None, **kwargs):
        if url.endswith("/reels/search"):
            return {"reels": [reel]}
        if url.endswith("/media/transcript"):
            return {"transcripts": []}
        assert url.endswith("/post/comments")
        return {"comments": comments}

    monkeypatch.setattr(http, "get", get)
    items, _ = pipeline._retrieve_stream(
        topic="coffee",
        subquery=schema.SubQuery(label="coffee", search_query="coffee", ranking_query="coffee",
            sources=["instagram"], weight=1.0),
        source="instagram", config={
            "SCRAPECREATORS_API_KEY": "fixture",
            "INCLUDE_SOURCES": "instagram,instagram_comments",
        }, depth="quick", date_range=WINDOW,
        runtime=schema.ProviderRuntime("local", "fixture", "fixture"), mock=False,
    )

    assert [comment["text"] for comment in items[0]["top_comments"]] == ["On cutoff"]
    assert items[0]["top_comments"][0]["date"] == WINDOW[1]


@pytest.mark.parametrize("bad_page", [None, {"success": False, "items": []}, {"items": {"error": "unknown"}}])
def test_invalid_feed_response_is_reported(monkeypatch, bad_page):
    monkeypatch.setattr(http, "get", lambda *args, **kwargs: bad_page)
    result = instagram.search_creator_feed("coffee", ["roaster"], *WINDOW, "quick", "fixture")
    assert result["_error_state"] == health.SCHEMA_DRIFT
    assert not result["items"]


def test_feed_flag_requires_a_named_creator_and_distinguishes_cached_modes():
    parser = cli.build_parser()
    for bad in ("", "@", "not a handle"):
        args = parser.parse_args(["coffee", "--ig-creator-feed", "--ig-creators", bad])
        with pytest.raises(SystemExit) as error:
            cli._main(parser, args, [])
        assert error.value.code == 2
    ordinary = parser.parse_args(["coffee", "--ig-creators", "roaster"])
    feed = parser.parse_args(["coffee", "--ig-creators", "roaster", "--ig-creator-feed"])
    assert cli._cache_research_options(ordinary)["ig_creator_feed"] is None
    assert cli._cache_research_options(feed)["ig_creator_feed"] is True
    assert "--ig-creator-feed" in cli._unsupported_hosted_options(feed)
