"""Pin the optional FetchGrid hydration of keyless Instagram Reel/post URLs.

With FETCHGRID_API_KEY set, shortform_oss.enrich_urls reads up to
_FG_MAX_READS_PER_RUN Instagram URLs through FetchGrid first and hands misses
and excess URLs to yt-dlp. Without the key nothing is called and the yt-dlp
path is unchanged. TikTok never uses it.
"""

import concurrent.futures
import json
from unittest import mock

import pytest

from lib import http, log, permission_preflight, shortform_oss

KEY = "sgw_test_dummy"
CODE_A = "DhVeGJ2ohfv"
CODE_B = "DguGoTcofLR"
CODE_C = "Df1AbCdEfGh"
URL_A = f"https://www.instagram.com/reel/{CODE_A}/"
URL_B = f"https://www.instagram.com/reel/{CODE_B}/"
URL_C = f"https://www.instagram.com/p/{CODE_C}/"


def _payload(
    code: str = CODE_A,
    plays: int | object = 42000,
    created_at: int | str | None = 1765368000,  # 2025-12-10T12:00:00Z
    **overrides,
) -> dict:
    post = {
        "id": "4059283003436832751",
        "code": code,
        "username": "creator",
        "caption": {"text": "testing the new thing #topic #words"},
        "created_at": created_at,
        "play_count": plays,
        "like_count": 900,
        "comment_count": 34,
        "duration": 21.5,
    }
    post.update(overrides)
    return {
        "ok": True,
        "code": "ok",
        "data": {
            "status": "ok",
            "post": post,
        },
    }


def _ytdlp_json_line(code: str, ts: int = 1765454400, views: int = 9100) -> str:
    return json.dumps({
        "id": code,
        "uploader": "fallback_creator",
        "description": "fallback post about new thing",
        "timestamp": ts,  # 2025-12-11T12:00:00Z
        "view_count": views,
        "like_count": 120,
        "comment_count": 8,
        "webpage_url": f"https://www.instagram.com/reel/{code}/",
    })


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

    @pytest.mark.parametrize(
        "bad_overrides",
        [
            {"play_count": -1},
            {"play_count": True},
            {"like_count": float("nan")},
            {"comment_count": "34"},
            {"duration": -0.5},
            {"username": 12345},
            {"caption": ["not", "a", "dict"]},
            {"caption": {"text": 999}},
            {"url": 123},
        ],
    )
    def test_malformed_fields_are_rejected(self, bad_overrides):
        assert shortform_oss.fg_to_ytdlp_shape(_payload(CODE_A, **bad_overrides)) is None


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
    def test_fetchgrid_first_then_ytdlp_for_misses_and_accurate_log_count(self):
        def post(url, body, **kwargs):
            if body["shortcode"] == CODE_A:
                return _payload(CODE_A)
            return {"ok": False, "code": "not_found"}

        logs = []
        with mock.patch.object(http, "post", side_effect=post), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value="") as batch, \
             mock.patch.object(log, "source_log", side_effect=lambda src, msg, **kw: logs.append((src, msg))):
            items = shortform_oss.enrich_urls(
                "instagram", [URL_A, URL_B], "new thing", config={"FETCHGRID_API_KEY": KEY},
            )
        assert [i["video_id"] for i in items] == [CODE_A]
        assert items[0]["_oss_backend"] == "fetchgrid"
        sent = [call.args[1] for call in batch.call_args_list]
        assert sent == [[URL_B]]
        # yt-dlp produced 0 items on the 1 remaining URL; FetchGrid's item must not inflate yt-dlp's log.
        assert any("yt-dlp enriched 0/1 posts" in msg for _src, msg in logs), logs

    @pytest.mark.parametrize(
        "bad_reply",
        [
            _payload("Mismatched99"),          # shortcode mismatch
            _payload(CODE_A, created_at=None),  # undated reply
            _payload(CODE_A, created_at=0),     # zero timestamp
            _payload(CODE_A, play_count=-5),    # malformed metric
        ],
    )
    def test_rejected_replies_fall_back_to_ytdlp(self, bad_reply):
        with mock.patch.object(http, "post", return_value=bad_reply), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value=_ytdlp_json_line(CODE_A)) as batch:
            items = shortform_oss.enrich_urls(
                "instagram", [URL_A], "new thing", config={"FETCHGRID_API_KEY": KEY},
            )
        batch.assert_called_once()
        assert batch.call_args.args[1] == [URL_A]
        assert len(items) == 1
        assert items[0]["video_id"] == CODE_A
        assert items[0].get("_oss_backend") != "fetchgrid"

    def test_shared_run_budget_caps_paid_reads_at_10_across_calls_and_threads(self):
        codes = [f"CodeSlot{i:02d}Ab" for i in range(15)]
        urls = [f"https://www.instagram.com/reel/{c}/" for c in codes]
        called_codes = []

        def post(url, body, **kwargs):
            called_codes.append(body["shortcode"])
            return _payload(body["shortcode"])

        shared_config = {"FETCHGRID_API_KEY": KEY}
        fallback_batches = []

        def fake_batch(kind, batch_urls, deadline, cancel):
            fallback_batches.extend(batch_urls)
            return "\n".join(_ytdlp_json_line(shortform_oss._post_id("instagram", u)) for u in batch_urls)

        with mock.patch.object(http, "post", side_effect=post), \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", side_effect=fake_batch):
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                futs = [
                    pool.submit(shortform_oss.enrich_urls, "instagram", urls[i:i + 5], "new thing", config=shared_config)
                    for i in (0, 5, 10)
                ]
                combined = [item for f in futs for item in f.result()]

        assert len(called_codes) == shortform_oss._FG_MAX_READS_PER_RUN == 10
        assert len(fallback_batches) == 5
        assert len(combined) == 15

    def test_tiktok_never_uses_fetchgrid(self):
        tt = "https://www.tiktok.com/@creator/video/7590000000000000001"
        with mock.patch.object(http, "post") as post, \
             mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value=""):
            shortform_oss.enrich_urls("tiktok", [tt], "t", config={"FETCHGRID_API_KEY": KEY})
        post.assert_not_called()


class TestSearchIntegration:
    def test_search_applies_date_window_to_fetchgrid_and_ytdlp_fallback(self):
        # CODE_A: 2025-12-10 (inside window); CODE_B: 2024-01-15 (outside window, dropped);
        # CODE_C: undated from FetchGrid -> falls back to yt-dlp dated 2025-12-11 (inside window).
        def post(url, body, **kwargs):
            code = body["shortcode"]
            if code == CODE_A:
                return _payload(CODE_A, plays=50000, created_at=1765368000)  # 2025-12-10
            if code == CODE_B:
                return _payload(CODE_B, plays=99000, created_at=1705320000)  # 2024-01-15
            return _payload(CODE_C, created_at=None)  # undated -> yt-dlp fallback

        with mock.patch("lib.youtube_yt.is_ytdlp_installed", return_value=True), \
             mock.patch.object(shortform_oss, "discover_urls", return_value=([URL_A, URL_B, URL_C], "brave")), \
             mock.patch.object(shortform_oss, "_outside_window", return_value=False), \
             mock.patch.object(http, "post", side_effect=post), \
             mock.patch.object(shortform_oss, "_enrich_batch", return_value=_ytdlp_json_line(CODE_C, ts=1765454400, views=12000)) as batch:
            res = shortform_oss.search(
                "instagram",
                "new thing",
                "2025-12-01",
                "2025-12-31",
                "default",
                {"FETCHGRID_API_KEY": KEY},
            )

        assert res.get("error") is None
        batch.assert_called_once()
        assert batch.call_args.args[1] == [URL_C]
        assert [i["video_id"] for i in res["items"]] == [CODE_A, CODE_C]
        assert res["items"][0]["_oss_backend"] == "fetchgrid"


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
