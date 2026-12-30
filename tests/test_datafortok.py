"""Pin the optional DataForTok hydration of keyless TikTok URLs.

With DATAFORTOK_API_KEY set, shortform_oss.enrich_urls reads TikTok URLs
through DataForTok first and hands only the misses to yt-dlp. Without the key
nothing is called and the yt-dlp path is unchanged. Instagram never uses it.
"""

import time
from unittest import mock

import pytest

from lib import http, permission_preflight, shortform_oss

KEY = "sk_test_dummy"
URL_A = "https://www.tiktok.com/@creator/video/7590000000000000001"
URL_B = "https://www.tiktok.com/@creator/video/7590000000000000002"


def _result(video_id: str, plays: int = 1200) -> dict:
    return {
        "id": video_id,
        "type": "video",
        "url": f"https://www.tiktok.com/@creator/video/{video_id}",
        "description": "testing the new thing #topic #words",
        "createdAt": "2026-12-10T12:00:00.000Z",
        "author": {"id": "1", "username": "creator", "nickname": "Creator"},
        "stats": {"plays": plays, "likes": 90, "comments": 7, "shares": 3, "saves": 5},
        "durationSeconds": 21,
    }


def _job(results=None, unavailable=None, status="succeeded") -> dict:
    return {
        "id": "job1",
        "status": status,
        "unavailable": unavailable,
        "results": results if results is not None else [],
    }


class TestShape:
    def test_maps_onto_ytdlp_keys(self):
        raw = shortform_oss.dft_to_ytdlp_shape(_result("7590000000000000001"))
        assert raw["id"] == "7590000000000000001"
        assert raw["uploader"] == "creator"
        assert raw["view_count"] == 1200
        assert raw["like_count"] == 90
        assert raw["comment_count"] == 7
        assert raw["repost_count"] == 3
        assert raw["duration"] == 21
        assert raw["timestamp"] is not None

    def test_item_matches_the_ytdlp_item(self):
        raw = shortform_oss.dft_to_ytdlp_shape(_result("7590000000000000001"))
        item = shortform_oss._item_from_ytdlp("tiktok", raw, "new thing")
        assert item["url"] == URL_A
        assert item["date"] == "2026-12-10"
        assert item["engagement"]["views"] == 1200
        assert item["hashtags"] == ["topic", "words"]

    def test_result_without_id_is_dropped(self):
        assert shortform_oss.dft_to_ytdlp_shape({"stats": {}}) is None


class TestHydrate:
    def test_no_key_calls_nothing(self):
        with mock.patch.object(http, "post") as post:
            raws, missed = shortform_oss.dft_hydrate([(URL_A, "1")], "")
        post.assert_not_called()
        assert raws == [] and missed == [URL_A]

    def test_request_shape(self):
        with mock.patch.object(http, "post", return_value=_job([_result("7590000000000000001")])) as post:
            raws, missed = shortform_oss.dft_hydrate([(URL_A, "7590000000000000001")], KEY)
        assert len(raws) == 1 and missed == []
        args, kwargs = post.call_args
        assert args[0] == "https://api.datafortok.com/v1/tiktok/video"
        assert args[1] == {"url": URL_A}
        assert kwargs["params"]["wait"] == "true"
        assert kwargs["headers"]["Authorization"] == f"Bearer {KEY}"
        assert kwargs["headers"]["Idempotency-Key"] == "last30days-tiktok-video-7590000000000000001"

    @pytest.mark.parametrize("job", [
        _job(unavailable={"reason": "private", "message": "private video"}),
        _job(status="running"),
        _job(status="failed"),
        _job(results=[]),
    ])
    def test_unanswered_jobs_are_misses(self, job):
        with mock.patch.object(http, "post", return_value=job):
            raws, missed = shortform_oss.dft_hydrate([(URL_A, "1")], KEY)
        assert raws == [] and missed == [URL_A]

    def test_402_stops_further_calls(self):
        calls = []

        def post(url, body, **kwargs):
            calls.append(body["url"])
            raise http.HTTPError("insufficient_credits", status_code=402)

        with mock.patch.object(shortform_oss, "_DFT_WORKERS", 1), \
             mock.patch.object(http, "post", side_effect=post):
            raws, missed = shortform_oss.dft_hydrate([(URL_A, "1"), (URL_B, "2")], KEY)
        assert calls == [URL_A]
        assert raws == [] and missed == [URL_A, URL_B]

    def test_other_errors_never_raise(self):
        with mock.patch.object(http, "post", side_effect=RuntimeError("boom")):
            raws, missed = shortform_oss.dft_hydrate([(URL_A, "1")], KEY)
        assert raws == [] and missed == [URL_A]


class TestEnrichUrls:
    def test_datafortok_first_then_ytdlp_for_misses(self):
        def post(url, body, **kwargs):
            if body["url"] == URL_A:
                return _job([_result("7590000000000000001")])
            return _job(unavailable={"reason": "not_found", "message": "gone"})

        with mock.patch.object(http, "post", side_effect=post), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value="") as batch:
            items = shortform_oss.enrich_urls(
                "tiktok", [URL_A, URL_B], "new thing", config={"DATAFORTOK_API_KEY": KEY},
            )
        assert [i["video_id"] for i in items] == ["7590000000000000001"]
        assert items[0]["_oss_backend"] == "datafortok"
        sent = [call.args[1] for call in batch.call_args_list]
        assert sent == [[URL_B]]

    def test_all_read_skips_ytdlp(self):
        with mock.patch.object(http, "post", return_value=_job([_result("7590000000000000001")])), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=False), \
             mock.patch.object(shortform_oss, "_enrich_batch") as batch:
            items = shortform_oss.enrich_urls(
                "tiktok", [URL_A], "new thing", config={"DATAFORTOK_API_KEY": KEY},
            )
        batch.assert_not_called()
        assert len(items) == 1

    def test_without_key_datafortok_is_not_called(self):
        with mock.patch.object(http, "post") as post, \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value="") as batch:
            shortform_oss.enrich_urls("tiktok", [URL_A], "new thing", config={})
        post.assert_not_called()
        assert batch.call_count == 1

    def test_instagram_never_uses_datafortok(self):
        ig = "https://www.instagram.com/reel/Cabc123/"
        with mock.patch.object(http, "post") as post, \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value=""):
            shortform_oss.enrich_urls("instagram", [ig], "t", config={"DATAFORTOK_API_KEY": KEY})
        post.assert_not_called()


@pytest.fixture
def fallback(monkeypatch):
    batch = mock.Mock(return_value="")
    monkeypatch.setattr(shortform_oss.youtube_yt, "is_ytdlp_installed", lambda: True)
    monkeypatch.setattr(shortform_oss, "_enrich_batch", batch)
    return batch


@pytest.mark.parametrize("bad", [
    {"error": "unexpected shape"},
    [_result("7590000000000000002")],
    [dict(_result("7590000000000000001"), createdAt=None)],
    [dict(_result("7590000000000000001"), author={}, url="")],
    [dict(_result("7590000000000000001"), description={1: 2})],
    [dict(_result("7590000000000000001"), url=URL_B)],
])
def test_unusable_reply_falls_back_for_just_that_url(bad, fallback):
    def post(url, body, **kwargs):
        return _job(bad if body["url"] == URL_A else [_result("7590000000000000002")])

    with mock.patch.object(http, "post", side_effect=post):
        items = shortform_oss.enrich_urls("tiktok", [URL_A, URL_B], "new", config={"DATAFORTOK_API_KEY": KEY})
    assert [item["url"] for item in items] == [URL_B]
    fallback.assert_called_once_with("tiktok", [URL_A], None, None)


@pytest.mark.parametrize(("field", "value"), [
    ("plays", "1200"),
    ("likes", True),
    ("comments", float("inf")),
    ("shares", -1),
    ("durationSeconds", float("nan")),
])
def test_invalid_metrics_fall_back_before_search_sort(field, value, fallback, monkeypatch):
    def post(url, body, **kwargs):
        result = _result(body["url"].rsplit("/", 1)[-1])
        if body["url"] == URL_A:
            target = result if field == "durationSeconds" else result["stats"]
            target[field] = value
        return _job([result])

    monkeypatch.setattr(shortform_oss, "discover_urls", lambda *a, **kw: ([URL_A, URL_B], "mock"))
    monkeypatch.setattr(shortform_oss, "creator_urls", lambda *a, **kw: [])
    monkeypatch.setattr(http, "post", post)
    result = shortform_oss.search(
        "tiktok", "new thing", "2025-01-01", "2026-12-31", "quick", {"DATAFORTOK_API_KEY": KEY},
    )
    assert [item["url"] for item in result["items"]] == [URL_B]
    fallback.assert_called_once_with("tiktok", [URL_A], None, None)


def test_reserve_time_for_ytdlp(fallback):
    now = time.monotonic()
    with mock.patch.object(http, "post", side_effect=http.DeadlineExceeded()) as post:
        shortform_oss.enrich_urls("tiktok", [URL_A], "new", deadline=now + 20, config={"DATAFORTOK_API_KEY": KEY})
    assert now < post.call_args.kwargs["deadline_monotonic"] <= now + 11
    fallback.assert_called_once_with("tiktok", [URL_A], now + 20, None)


def test_optional_reader_can_supply_a_post_when_local_extraction_is_empty(fallback):
    assert not shortform_oss.enrich_urls("tiktok", [URL_A], "new", config={})
    with mock.patch.object(http, "post", return_value=_job([_result("7590000000000000001")])):
        items = shortform_oss.enrich_urls("tiktok", [URL_A], "new", config={"DATAFORTOK_API_KEY": KEY})
    assert [item["url"] for item in items] == [URL_A]
    fallback.assert_called_once()


@pytest.mark.parametrize("status", [401, 402, 403])
def test_stop_survives_run_config_copies_but_not_next_run(status, fallback):
    config = {"DATAFORTOK_API_KEY": KEY}
    with mock.patch.object(http, "post", side_effect=http.HTTPError("rejected", status_code=status)) as post:
        shortform_oss.enrich_urls("tiktok", [URL_A], "new", config=config)
        shortform_oss.enrich_urls("tiktok", [URL_B], "new", config=dict(config))
        assert post.call_count == 1
        assert fallback.call_count == 2
        shortform_oss.enrich_urls("tiktok", [URL_B], "new", config={"DATAFORTOK_API_KEY": KEY})
        assert post.call_count == 2


def test_preflight_discloses_optional_metered_reader_without_key_value():
    config = {"DATAFORTOK_API_KEY": KEY}
    diagnose = {"available_sources": ["tiktok"]}
    report = permission_preflight.build(config, diagnose)
    assert report["credentials"]["datafortok"]["present"] is True
    assert KEY not in str(report)
    assert "api.datafortok.com" in report["network"]["tiktok_reader"]
    assert "metered" in permission_preflight.render_text(report)
    for options, requested in [({}, None), (config, ["instagram"])]:
        other = permission_preflight.build(options, diagnose, requested_sources=requested)
        assert other["network"]["tiktok_reader"] is None
