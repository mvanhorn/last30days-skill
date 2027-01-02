"""Pin the optional FetchGrid hydration of keyless Instagram Reel/post URLs.

With FETCHGRID_API_KEY set, shortform_oss.enrich_urls reads Instagram URLs
through FetchGrid first and hands only the misses to yt-dlp. Without the key
nothing is called and the yt-dlp path is unchanged. TikTok never uses it.
"""

import time
from unittest import mock

import pytest

from lib import http, permission_preflight, shortform_oss

KEY = "sgw_test_dummy"
CODE_A = "DhVeGJ2ohfv"
CODE_B = "DguGoTcofLR"
URL_A = f"https://www.instagram.com/reel/{CODE_A}/"
URL_B = f"https://www.instagram.com/reel/{CODE_B}/"


def _payload(code: str = CODE_A, plays: int = 42000) -> dict:
    return {
        "ok": True,
        "code": "ok",
        "data": {
            "status": "ok",
            "post": {
                "id": "4059283003436832751",
                "code": code,
                "username": "creator",
                "caption": {"text": "testing the new thing #topic #words"},
                "created_at": 1765368000,  # 2025-12-10T12:00:00Z
                "play_count": plays,
                "like_count": 900,
                "comment_count": 34,
                "duration": 21.5,
            },
        },
    }


class TestShape:
    def test_maps_onto_ytdlp_keys(self):
        raw = shortform_oss.fg_to_ytdlp_shape(_payload(CODE_A))
        assert raw["id"] == CODE_A
        assert raw["uploader"] == "creator"
        assert raw["view_count"] == 42000
        assert raw["like_count"] == 900
        assert raw["comment_count"] == 34
        assert raw["duration"] == 21.5
        assert raw["timestamp"] == 1765368000.0

    def test_item_matches_ytdlp_item(self):
        raw = shortform_oss.fg_to_ytdlp_shape(_payload(CODE_A))
        item = shortform_oss._item_from_ytdlp("instagram", raw, "new thing")
        assert item["url"] == URL_A
        assert item["date"] == "2025-12-10"
        assert item["engagement"]["views"] == 42000
        assert item["hashtags"] == ["topic", "words"]

    def test_missing_code_is_dropped(self):
        assert shortform_oss.fg_to_ytdlp_shape({"ok": True, "data": {"post": {}}}) is None


class TestHydrate:
    def test_no_key_calls_nothing(self):
        with mock.patch.object(http, "post") as post:
            raws, missed = shortform_oss.fg_hydrate([(URL_A, CODE_A)], "")
        post.assert_not_called()
        assert raws == [] and missed == [URL_A]

    def test_request_shape(self):
        with mock.patch.object(http, "post", return_value=_payload(CODE_A)) as post:
            raws, missed = shortform_oss.fg_hydrate([(URL_A, CODE_A)], KEY)
        assert len(raws) == 1 and missed == []
        args, kwargs = post.call_args
        assert args[0] == "https://api.fetchgrid.cc/v1/instagram/post"
        assert args[1] == {"shortcode": CODE_A}
        assert kwargs["headers"]["Authorization"] == f"Bearer {KEY}"
        assert kwargs["headers"]["Idempotency-Key"] == f"last30days-instagram-post-{CODE_A}"

    def test_402_stops_further_calls(self):
        calls = []

        def post(url, body, **kwargs):
            calls.append(body["shortcode"])
            raise http.HTTPError("insufficient_credits", status_code=402)

        with mock.patch.object(shortform_oss, "_FG_WORKERS", 1), \
             mock.patch.object(http, "post", side_effect=post):
            raws, missed = shortform_oss.fg_hydrate([(URL_A, CODE_A), (URL_B, CODE_B)], KEY)
        assert calls == [CODE_A]
        assert raws == [] and missed == [URL_A, URL_B]


class TestEnrichUrls:
    def test_fetchgrid_first_then_ytdlp_for_misses(self):
        def post(url, body, **kwargs):
            if body["shortcode"] == CODE_A:
                return _payload(CODE_A)
            return {"ok": False, "code": "not_found"}

        with mock.patch.object(http, "post", side_effect=post), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value="") as batch:
            items = shortform_oss.enrich_urls(
                "instagram", [URL_A, URL_B], "new thing", config={"FETCHGRID_API_KEY": KEY},
            )
        assert [i["video_id"] for i in items] == [CODE_A]
        assert items[0]["_oss_backend"] == "fetchgrid"
        sent = [call.args[1] for call in batch.call_args_list]
        assert sent == [[URL_B]]

    def test_tiktok_never_uses_fetchgrid(self):
        tt = "https://www.tiktok.com/@creator/video/7590000000000000001"
        with mock.patch.object(http, "post") as post, \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value=""):
            shortform_oss.enrich_urls("tiktok", [tt], "t", config={"FETCHGRID_API_KEY": KEY})
        post.assert_not_called()


def test_preflight_discloses_optional_instagram_reader_without_key_value():
    config = {"FETCHGRID_API_KEY": KEY}
    diagnose = {"available_sources": ["instagram"]}
    report = permission_preflight.build(config, diagnose)
    assert report["credentials"]["fetchgrid"]["present"] is True
    assert KEY not in str(report)
    assert "api.fetchgrid.cc" in report["network"]["instagram_reader"]
    assert "metered" in permission_preflight.render_text(report)
    for options, requested in [({}, None), (config, ["tiktok"])]:
        other = permission_preflight.build(options, diagnose, requested_sources=requested)
        assert other["network"]["instagram_reader"] is None
