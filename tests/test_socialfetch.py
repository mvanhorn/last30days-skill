"""Optional Social Fetch provider fallback (#1876)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from unittest import mock

from lib import env, http, pipeline, socialfetch

ROOT = Path(__file__).resolve().parents[1]
CONFIG = {"SOCIALFETCH_API_KEY": "sfk-dummy-key"}


def _payload(data):
    return {"data": data, "meta": {"requestId": "req_test", "creditsCharged": 1, "version": "v1"}}


def test_key_is_registered_and_documented():
    assert "SOCIALFETCH_API_KEY" in env.KEYCHAIN_KEYS
    text = (ROOT / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert "SOCIALFETCH_API_KEY" in text
    assert "https://api.socialfetch.dev/mcp" in text
    for script in ("setup-keychain.sh", "setup-pass.sh"):
        body = (ROOT / "skills" / "last30days" / "scripts" / script).read_text(encoding="utf-8")
        assert "SOCIALFETCH_API_KEY" in body


def test_availability_uses_the_optional_key_without_shortform_tools(monkeypatch):
    monkeypatch.setattr(env, "is_shortform_oss_available", lambda *_a, **_k: False)
    assert env.is_socialfetch_available(CONFIG) is True
    assert env.is_tiktok_available(CONFIG) is True
    assert env.is_instagram_available(CONFIG) is True
    assert env.is_tiktok_available({}) is False
    assert env.is_instagram_available({}) is False


def test_base_url_override_requires_https(monkeypatch):
    assert socialfetch.base_url({**CONFIG, "SOCIALFETCH_BASE_URL": "https://proxy.example.com/"}) == (
        "https://proxy.example.com"
    )
    with mock.patch.object(socialfetch, "_log"):
        assert socialfetch.base_url(
            {**CONFIG, "SOCIALFETCH_BASE_URL": "http://proxy.example.com"}
        ) == socialfetch.API_BASE


def test_available_sources_include_the_fallback_lanes():
    config = {
        **CONFIG,
        "INCLUDE_SOURCES": "linkedin",
    }
    with (
        mock.patch.object(env, "is_shortform_oss_available", lambda *_a, **_k: False),
        mock.patch.object(env, "get_x_source", return_value=None),
        mock.patch.object(env, "x_pending_browser_auth", return_value=False),
        mock.patch.object(pipeline, "_resolve_ytdlp", return_value=(False, None)),
        mock.patch.object(pipeline, "which", return_value=None),
        mock.patch.object(env, "is_youtube_comments_available", return_value=False),
    ):
        sources = pipeline.available_sources(config)

    for source in ("tiktok", "instagram", "youtube", "linkedin", "x"):
        assert source in sources


def test_tiktok_search_maps_the_envelope_and_filters_the_window():
    payload = _payload({
        "videos": [
            {
                "id": "7470969622276164906",
                "caption": "Social Fetch TikTok",
                "createdAt": "2026-06-10T12:00:00.000Z",
                "url": "https://www.tiktok.com/@example/video/7470969622276164906",
                "durationMs": 12000,
                "stats": {"views": 1000, "likes": 50, "comments": 4, "shares": 2},
                "details": {"author": {"uniqueId": "example"}},
            },
            {
                "id": "old",
                "caption": "outside the window",
                "createdAt": "2025-01-01T00:00:00.000Z",
            },
        ],
        "page": {"hasMore": False, "nextCursor": None},
    })
    with mock.patch.object(socialfetch.http, "get", return_value=payload) as get:
        result = socialfetch.search_tiktok(
            "topic", "2026-06-01", "2026-07-01", config=CONFIG
        )

    assert [item["video_id"] for item in result["items"]] == ["7470969622276164906"]
    assert result["items"][0]["author_name"] == "example"
    assert result["items"][0]["engagement"]["views"] == 1000
    assert get.call_args.kwargs["headers"]["x-api-key"] == "sfk-dummy-key"


def test_youtube_search_maps_videos_and_duration():
    payload = _payload({
        "videos": [
            {
                "id": "dQw4w9WgXcQ",
                "title": "Social Fetch YouTube",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "publishedAt": "2026-06-15T00:00:00Z",
                "viewCount": 2000,
                "likeCount": 20,
                "commentCount": 3,
                "durationSeconds": 90,
                "channel": {"name": "Example Channel"},
            }
        ]
    })
    with mock.patch.object(socialfetch.http, "get", return_value=payload):
        result = socialfetch.search_youtube(
            "topic", "2026-06-01", "2026-07-01", config=CONFIG
        )

    item = result["items"][0]
    assert item["video_id"] == "dQw4w9WgXcQ"
    assert item["channel_name"] == "Example Channel"
    assert item["engagement"] == {"views": 2000, "likes": 20, "comments": 3}


def test_instagram_search_maps_reels():
    payload = _payload({
        "media": [
            {
                "id": "3743203523740753629",
                "url": "https://www.instagram.com/reel/DPyh8XCjt7d/",
                "caption": "Social Fetch Instagram",
                "createdAt": "2026-06-12T12:26:41.000Z",
                "owner": {"handle": "brewhaus.coffee"},
                "metrics": {"likeCount": 300, "commentCount": 7, "playCount": 5000},
                "durationSec": 8.3,
            }
        ],
        "page": {"hasMore": False, "nextCursor": None},
    })
    with mock.patch.object(socialfetch.http, "get", return_value=payload):
        result = socialfetch.search_instagram(
            "topic", "2026-06-01", "2026-07-01", config=CONFIG
        )

    item = result["items"][0]
    assert item["video_id"] == "3743203523740753629"
    assert item["author_name"] == "brewhaus.coffee"
    assert item["engagement"] == {"views": 5000, "likes": 300, "comments": 7}


def test_linkedin_search_returns_posts_for_the_existing_parser():
    payload = _payload({
        "posts": [
            {
                "id": "7354600338621906944",
                "url": "https://www.linkedin.com/posts/example-activity-7354600338621906944",
                "text": "Social Fetch LinkedIn",
                "publishedAt": "2026-06-20T19:56:02.566Z",
                "author": {"name": "Example Author", "profileUrl": "https://www.linkedin.com/in/example"},
                "metrics": {"reactions": 21, "comments": 2},
            }
        ]
    })
    with mock.patch.object(socialfetch.http, "get", return_value=payload):
        result = socialfetch.search_linkedin(
            "topic", "2026-06-01", "2026-07-01", config=CONFIG
        )

    post = result["posts"][0]
    assert post["description"] == "Social Fetch LinkedIn"
    assert post["author"]["name"] == "Example Author"
    assert post["likes"] == 21


def test_x_search_maps_tweets():
    payload = _payload({
        "tweets": [
            {
                "id": "1",
                "url": "https://x.com/example/status/1",
                "text": "Social Fetch X",
                "createdAt": "2026-06-18T00:00:00Z",
                "author": {"handle": "example"},
                "metrics": {"likes": 11, "retweets": 2, "replies": 1, "quotes": 0},
            }
        ]
    })
    with mock.patch.object(socialfetch.http, "get", return_value=payload):
        result = socialfetch.search_twitter("topic", "2026-06-01", "2026-07-01", config=CONFIG)

    item = result["items"][0]
    assert item["author_handle"] == "example"
    assert item["engagement"] == {"likes": 11, "reposts": 2, "replies": 1, "quotes": 0}


def test_reddit_search_and_comment_helpers_map_the_envelope():
    search_payload = _payload({
        "posts": [
            {
                "id": "ablzuq",
                "title": "Social Fetch Reddit",
                "bodyText": "body",
                "url": "https://www.reddit.com/r/example/comments/ablzuq/post/",
                "subreddit": "example",
                "score": 42,
                "commentCount": 9,
                "createdAt": "2026-06-18T00:00:00Z",
            }
        ]
    })
    with mock.patch.object(socialfetch.http, "get", return_value=search_payload):
        result = socialfetch.reddit_search("topic", "2026-06-01", "2026-07-01", config=CONFIG)

    assert result["items"][0]["reddit_id"] == "ablzuq"
    assert result["items"][0]["engagement"]["score"] == 42

    comments_payload = _payload({
        "comments": [
            {"id": "a", "text": "low", "score": 1, "author": "a"},
            {"id": "b", "text": "high", "score": 10, "author": "b"},
        ]
    })
    with mock.patch.object(socialfetch.http, "get", return_value=comments_payload):
        comments = socialfetch.fetch_reddit_comments(
            "https://www.reddit.com/r/example/comments/ablzuq/post/",
            config=CONFIG,
            limit=1,
        )

    assert [comment["text"] for comment in comments["comments"]] == ["high"]


def test_profile_lookups_read_the_shared_envelope():
    with mock.patch.object(
        socialfetch.http,
        "get",
        return_value=_payload({
            "lookupStatus": "found",
            "profile": {"handle": "example", "displayName": "Example"},
        }),
    ):
        instagram = socialfetch.instagram_profile("@example", config=CONFIG)
    assert instagram["profile"]["handle"] == "example"

    with mock.patch.object(
        socialfetch.http,
        "get",
        return_value=_payload({
            "lookupStatus": "found",
            "profile": {"name": "Example Author"},
        }),
    ):
        linkedin = socialfetch.linkedin_profile(
            "https://www.linkedin.com/in/example", config=CONFIG
        )
    assert linkedin["profile"]["name"] == "Example Author"


def test_provider_failure_becomes_a_source_error():
    error = http.HTTPError("HTTP 402: Insufficient credits", 402, "")
    with mock.patch.object(socialfetch.http, "get", side_effect=error):
        result = socialfetch.search_tiktok(
            "topic", "2026-06-01", "2026-07-01", config=CONFIG
        )

    assert result["items"] == []
    assert "HTTP 402" in result["error"]


def test_transcript_helpers_read_the_shared_envelope():
    with mock.patch.object(
        socialfetch.http,
        "get",
        return_value=_payload({
            "lookupStatus": "found",
            "transcript": {"plainText": "YouTube transcript", "languageCode": "en"},
        }),
    ):
        youtube = socialfetch.youtube_transcript("https://www.youtube.com/watch?v=x", config=CONFIG)
    assert youtube["transcript"] == "YouTube transcript"

    with mock.patch.object(
        socialfetch.http,
        "get",
        return_value=_payload({
            "lookupStatus": "found",
            "transcript": {"content": "TikTok transcript", "format": "text"},
        }),
    ):
        tiktok = socialfetch.tiktok_transcript("https://www.tiktok.com/@x/video/1", config=CONFIG)
    assert tiktok["transcript"] == "TikTok transcript"


def test_missing_key_returns_a_clear_error_without_an_http_call():
    with mock.patch.object(socialfetch.http, "get") as get:
        result = socialfetch.search_tiktok("topic", "2026-06-01", "2026-07-01", config={})
    get.assert_not_called()
    assert result["items"] == []
    assert "SOCIALFETCH_API_KEY" in result["error"]


def test_current_windows_keep_relative_date_filters():
    end = dt.date.today()
    start = end - dt.timedelta(days=6)
    from_date, to_date = start.isoformat(), end.isoformat()
    payload = _payload({"videos": [], "media": [], "posts": []})
    with mock.patch.object(socialfetch.http, "get", return_value=payload) as get:
        socialfetch.search_youtube("topic", from_date, to_date, config=CONFIG)
        assert get.call_args.kwargs["params"]["uploadDate"] == "this_week"
        socialfetch.search_linkedin("topic", from_date, to_date, config=CONFIG)
        assert get.call_args.kwargs["params"]["datePosted"] == "last-week"
        socialfetch.search_tiktok("topic", from_date, to_date, config=CONFIG)
        assert get.call_args.kwargs["params"]["datePosted"] == "this-month"
        socialfetch.search_reddit("topic", from_date, to_date, config=CONFIG)
        assert get.call_args.kwargs["params"]["timeframe"] == "week"


def test_historical_windows_do_not_request_current_posts():
    end = dt.date.today() - dt.timedelta(days=800)
    start = end - dt.timedelta(days=6)
    from_date, to_date = start.isoformat(), end.isoformat()
    payload = _payload({"videos": [], "media": [], "posts": []})
    with mock.patch.object(socialfetch.http, "get", return_value=payload) as get:
        socialfetch.search_youtube("topic", from_date, to_date, config=CONFIG)
        assert "uploadDate" not in get.call_args.kwargs["params"]
        socialfetch.search_linkedin("topic", from_date, to_date, config=CONFIG)
        assert "datePosted" not in get.call_args.kwargs["params"]
        socialfetch.search_tiktok("topic", from_date, to_date, config=CONFIG)
        assert "datePosted" not in get.call_args.kwargs["params"]
        socialfetch.search_reddit("topic", from_date, to_date, config=CONFIG)
        assert get.call_args.kwargs["params"]["timeframe"] == "all"


def test_socialfetch_x_fallback_respects_host_policy_and_pin(monkeypatch):
    monkeypatch.setattr(env, "x_host_lane_declared", lambda _config: False)
    assert env.x_socialfetch_fallback(CONFIG) is True
    assert env.x_socialfetch_fallback(
        {**CONFIG, "LAST30DAYS_HOST": env.GROK_BOT_HOST}
    ) is False
    assert env.x_socialfetch_fallback(
        {**CONFIG, "LAST30DAYS_X_BACKEND": "bird"}
    ) is False
    assert env.x_socialfetch_fallback(
        {**CONFIG, "LAST30DAYS_X_BACKEND": "auto"}
    ) is True


def test_x_resolution_offers_socialfetch_only_off_official_hosts(monkeypatch):
    from lib import backends, doctor, health

    monkeypatch.setattr(env, "x_host_lane_declared", lambda _config: False)

    def fake_probe(spec, _config):
        status = health.OK if spec.name == "socialfetch" else health.MISSING
        return backends.BackendFinding(name=spec.name, status=status, requires=spec.requires)

    monkeypatch.setattr(backends, "_run_probe", fake_probe)

    allowed = backends.resolve("x", CONFIG)
    assert allowed.active_backend == "socialfetch"
    assert doctor._x_record(CONFIG)["active_backend"] == "socialfetch"

    official_config = {**CONFIG, "LAST30DAYS_HOST": env.GROK_BOT_HOST}
    official = backends.resolve("x", official_config)
    assert "socialfetch" not in [finding.name for finding in official.findings]
    assert doctor._x_record(official_config)["status"] == "unconfigured"


def test_grok_bot_does_not_advertise_socialfetch_x():
    config = {**CONFIG, "LAST30DAYS_HOST": env.GROK_BOT_HOST}
    with (
        mock.patch.object(env, "is_shortform_oss_available", lambda *_a, **_k: False),
        mock.patch.object(env, "get_x_source", return_value=None),
        mock.patch.object(env, "x_pending_browser_auth", return_value=False),
        mock.patch.object(env, "x_host_lane_declared", return_value=False),
        mock.patch.object(pipeline, "_resolve_ytdlp", return_value=(False, None)),
        mock.patch.object(pipeline, "which", return_value=None),
        mock.patch.object(env, "is_youtube_comments_available", return_value=False),
    ):
        sources = pipeline.available_sources(config)

    assert "x" not in sources
