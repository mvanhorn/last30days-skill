import unittest
from unittest.mock import patch

from lib import instagram
from lib.instagram import _parse_items


class TestInstagramOwnerTypeSafety(unittest.TestCase):
    def _make_raw(self, **overrides):
        base = {
            "id": "1",
            "code": "ABC123",
            "caption": "test caption",
            "owner": {"username": "testuser"},
        }
        base.update(overrides)
        return base

    def test_owner_as_dict(self):
        items = _parse_items([self._make_raw()], "test")
        self.assertEqual("testuser", items[0]["author_name"])

    def test_owner_as_string(self):
        items = _parse_items([self._make_raw(owner="stringuser")], "test")
        self.assertEqual("stringuser", items[0]["author_name"])

    def test_owner_missing(self):
        raw = self._make_raw()
        del raw["owner"]
        items = _parse_items([raw], "test")
        self.assertEqual("", items[0]["author_name"])

    def test_owner_none(self):
        items = _parse_items([self._make_raw(owner=None)], "test")
        self.assertEqual("", items[0]["author_name"])

    def test_user_field_fallback(self):
        raw = self._make_raw()
        del raw["owner"]
        raw["user"] = {"username": "fallbackuser"}
        items = _parse_items([raw], "test")
        self.assertEqual("fallbackuser", items[0]["author_name"])


class TestMissingEngagementCountsStayMissing(unittest.TestCase):
    """ScrapeCreators hides like/comment counts on some posts.

    Reporting a hidden count as a zero tells readers the post has no
    engagement, so a missing count stays absent and a reported zero stays
    zero — the same rule the yt-dlp path already follows.
    """

    def _make_raw(self, **overrides):
        base = {
            "id": "1",
            "code": "ABC123",
            "caption": "test caption",
            "owner": {"username": "testuser"},
            "video_play_count": 100,
            "like_count": 45,
            "comment_count": 6,
        }
        base.update(overrides)
        return base

    def test_missing_counts_stay_missing(self):
        raw = self._make_raw()
        del raw["like_count"]
        raw["comment_count"] = None
        items = _parse_items([raw], "test")
        self.assertEqual(
            {"views": 100, "likes": None, "comments": None}, items[0]["engagement"]
        )

    def test_reported_zero_stays_zero(self):
        items = _parse_items(
            [self._make_raw(like_count=0, comment_count=0)], "test"
        )
        self.assertEqual(
            {"views": 100, "likes": 0, "comments": 0}, items[0]["engagement"]
        )

    def _make_media(self, **overrides):
        media = {
            "id": "reel-1017",
            "shortcode": "ABC123",
            "caption": "test caption",
            "taken_at_timestamp": 1754038400,
            "video_play_count": 100,
            "edge_media_preview_like": {"count": 45},
            "edge_media_to_parent_comment": {"count": 6},
        }
        media.update(overrides)
        return {"data": {"xdt_shortcode_media": media}}

    def test_google_post_detail_missing_counts_stay_missing(self):
        payload = self._make_media(
            edge_media_preview_like={},
            edge_media_to_parent_comment={"count": None},
        )
        post = instagram._normalize_google_post(
            payload, "https://www.instagram.com/reel/ABC123/"
        )
        self.assertIsNone(post["like_count"])
        self.assertIsNone(post["comment_count"])

    def test_google_post_detail_reported_zero_stays_zero(self):
        payload = self._make_media(
            edge_media_preview_like={"count": 0},
            edge_media_to_parent_comment={"count": 0},
        )
        post = instagram._normalize_google_post(
            payload, "https://www.instagram.com/reel/ABC123/"
        )
        self.assertEqual(0, post["like_count"])
        self.assertEqual(0, post["comment_count"])


class TestInstagramUserReelsEnvelope(unittest.TestCase):
    def test_wrapped_user_reel_is_parsed_with_its_fields(self):
        from unittest.mock import patch
        from lib import instagram

        reel = {
            "id": "reel-1017",
            "code": "ABC1017",
            "taken_at": "2026-08-01T12:34:56.000Z",
            "caption": {"text": "Wrapped reel caption"},
            "video_play_count": 123,
            "like_count": 45,
            "comment_count": 6,
        }
        response = {"items": [{"media": reel}]}

        with patch.object(instagram.http, "get", return_value=response):
            raw_items = instagram._user_reels("creator", token="test-token")

        items = _parse_items(raw_items, "wrapped reel")

        self.assertEqual(1, len(items))
        self.assertEqual("reel-1017", items[0]["video_id"])
        self.assertEqual("2026-08-01", items[0]["date"])
        self.assertEqual("Wrapped reel caption", items[0]["text"])
        self.assertEqual(
            {"views": 123, "likes": 45, "comments": 6},
            items[0]["engagement"],
        )


class TestInstagramComments(unittest.TestCase):
    """U1: Instagram comment fetching via ScrapeCreators."""

    def test_fetch_post_comments_parses_and_sorts_by_likes(self):
        from unittest.mock import patch
        from lib import instagram

        fake = {
            "success": True,
            "comments": [
                {"text": "mid", "comment_like_count": 3,
                 "created_at": "2026-07-04T14:27:58.000Z", "user": {"username": "bob"}},
                {"text": "gold", "comment_like_count": 500,
                 "created_at": "2026-07-03T10:00:00.000Z", "user": {"username": "alice"}},
                {"text": "", "comment_like_count": 999,
                 "created_at": "2026-07-02T10:00:00.000Z", "user": {"username": "skip"}},
            ],
            "cursor": None,
        }
        with patch.object(instagram.http, "get", return_value=fake):
            out = instagram._fetch_post_comments(
                "https://www.instagram.com/reel/ABC/", token="k", max_comments=5,
            )
        # Empty-text dropped; sorted desc by comment_like_count.
        self.assertEqual([c["text"] for c in out], ["gold", "mid"])
        self.assertEqual(out[0]["comment_like_count"], 500)
        self.assertEqual(out[0]["author"], "alice")
        self.assertEqual(out[0]["date"], "2026-07-03")

    def test_fetch_post_comments_error_returns_empty(self):
        from unittest.mock import patch
        from lib import instagram

        def _boom(*a, **k):
            raise RuntimeError("network")

        with patch.object(instagram.http, "get", side_effect=_boom):
            out = instagram._fetch_post_comments("https://x/", token="k")
        self.assertEqual(out, [])

    def test_enrich_with_comments_no_token_or_items_noop(self):
        from lib import instagram
        self.assertEqual([], instagram.enrich_with_comments([], token="k"))
        items = [{"url": "u", "engagement": {"likes": 5}}]
        self.assertEqual(items, instagram.enrich_with_comments(items, token=""))
        self.assertNotIn("top_comments", items[0])

    def test_is_instagram_comments_available_gate(self):
        from lib import env
        self.assertFalse(env.is_instagram_comments_available({}))
        self.assertFalse(env.is_instagram_comments_available(
            {"SCRAPECREATORS_API_KEY": "k"}))  # key but no INCLUDE_SOURCES
        self.assertFalse(env.is_instagram_comments_available(
            {"INCLUDE_SOURCES": "instagram_comments"}))  # opt-in but no key
        self.assertTrue(env.is_instagram_comments_available(
            {"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "tiktok,instagram_comments"}))

    def test_fetch_post_comments_is_uploader_tri_state(self):
        from unittest.mock import patch
        from lib import instagram

        fake = {
            "comments": [
                {"text": "from creator", "comment_like_count": 30, "user": {"username": "@Alice"}},
                {"text": "from viewer", "comment_like_count": 20, "user": {"username": "bob"}},
                {"text": "missing commenter handle", "comment_like_count": 10, "user": {}},
            ],
        }
        with patch.object(instagram.http, "get", return_value=fake):
            with_creator = instagram._fetch_post_comments(
                "https://www.instagram.com/reel/ABC/", token="k", max_comments=5, creator="alice",
            )
            without_creator = instagram._fetch_post_comments(
                "https://www.instagram.com/reel/ABC/", token="k", max_comments=5, creator="",
            )

        self.assertIs(True, with_creator[0]["is_uploader"])
        self.assertIs(False, with_creator[1]["is_uploader"])
        self.assertNotIn("is_uploader", with_creator[2])
        for comment in without_creator:
            self.assertNotIn("is_uploader", comment)


class TestExpandInstagramQueries(unittest.TestCase):
    """Tests for expand_instagram_queries() multi-query generation."""

    def test_default_depth_returns_two_plus_queries(self):
        from lib.instagram import expand_instagram_queries
        queries = expand_instagram_queries("Kanye West", "default")
        self.assertGreaterEqual(len(queries), 2)
        # Breaking_news intent should include reaction/edit variant
        variant_found = any(
            "reaction" in q.lower() or "edit" in q.lower()
            for q in queries
        )
        self.assertTrue(variant_found, f"Expected reaction/edit variant: {queries}")

    def test_quick_depth_returns_one_query(self):
        from lib.instagram import expand_instagram_queries
        queries = expand_instagram_queries("Kanye West", "quick")
        self.assertEqual(len(queries), 1)

class TestInstagramTakenAtDate(unittest.TestCase):
    def _date(self, taken_at):
        items = _parse_items([{"id": "1", "caption": "Acme", "taken_at": taken_at}], "Acme")
        return items[0]["date"]

    def test_unix_timestamp_string_is_converted(self):
        # 1794744000 is 2026-11-15 12:00 UTC
        self.assertEqual("2026-11-15", self._date("1794744000"))

    def test_unix_timestamp_int_and_iso_string_still_work(self):
        self.assertEqual("2026-11-15", self._date(1794744000))
        self.assertEqual("2026-11-15", self._date("2026-11-15T12:00:00.000Z"))
        self.assertEqual("2026-11-15", self._date(" 1794744000.0 "))
        self.assertEqual("2026-11-15", self._date("2026-11-16T01:00:00+02:00"))

    def test_unrecognized_values_stay_undated(self):
        for value in ("12 Jan 2026", "2026-02-30", "2026-02-26 (posted)", True, {}, None):
            with self.subTest(value=value):
                self.assertIsNone(self._date(value))

    def test_keyword_search_keeps_undated_reels_with_in_window_hits(self):
        reels = [
            {"id": "unknown", "taken_at": "12 Jan 2026"},
            {"id": "current", "taken_at": "1750000000"},
            {"id": "old", "taken_at": "2025-06-14"},
        ]
        with patch.object(instagram.http, "get", return_value={"reels": reels}):
            result = instagram.search_instagram("Acme", "2025-06-15", "2025-06-15", token="fake")
        self.assertEqual({i["video_id"]: i["date"] for i in result["items"]},
                         {"unknown": None, "current": "2025-06-15"})

    def test_outside_window_reels_cannot_take_paid_transcript_slots(self):
        old = {"id": "old", "taken_at": "2025-06-14", "play_count": 10000}
        new = {"id": "new", "taken_at": "2025-06-15", "play_count": 1}
        future = {"id": "later", "taken_at": "2025-06-16", "play_count": 9000}
        with (
            patch.object(instagram, "_user_reels", return_value=[future, {"id": "unknown"}]),
            patch.object(instagram, "expand_instagram_queries", return_value=["Acme", "Acme news"]),
            patch.object(instagram.http, "get", side_effect=[{"reels": [old]}, {"reels": [new]}]),
            patch.object(instagram, "fetch_captions", return_value={}) as captions,
        ):
            result = instagram.search_and_enrich(
                "Acme", "2025-06-15", "2025-06-15", token="fake", ig_creators=["acme"],
            )
        captions.assert_called_once()
        self.assertEqual([i["video_id"] for i in captions.call_args.args[0]], ["new", "unknown"])
        self.assertEqual([i["video_id"] for i in result["items"]], ["new", "unknown"])

    def test_all_stale_reels_skip_paid_transcripts(self):
        with patch.object(instagram.http, "get", return_value={"reels": [
            {"id": "old", "taken_at": "2025-06-14"},
        ]}), patch.object(instagram, "fetch_captions", return_value={}) as captions:
            result = instagram.search_and_enrich(
                "Acme", "2025-06-15", "2025-06-15", token="fake", depth="quick",
            )
        captions.assert_not_called()
        self.assertEqual(result["items"], [])

    def test_google_fallback_still_requires_a_date(self):
        with patch.object(instagram.http, "get", return_value={"reels": []}), patch.object(
            instagram, "_google_reel_fallback", return_value=[{"id": "unknown"}],
        ):
            result = instagram.search_instagram("Acme", "2025-06-15", "2025-06-15", token="fake")
        self.assertEqual(result["items"], [])


class TestInstagramEngagementViews(unittest.TestCase):
    def test_missing_play_count_stays_none_while_explicit_zero_is_zero(self):
        items = _parse_items([
            {"id": "1", "code": "A", "caption": "no views"},
            {"id": "2", "code": "B", "caption": "zero play", "video_play_count": 0},
            {"id": "3", "code": "C", "caption": "zero view", "video_view_count": 0},
            {"id": "4", "code": "D", "caption": "zero count", "play_count": 0},
        ], "test")
        self.assertIsNone(items[0]["engagement"]["views"])
        self.assertEqual(0, items[1]["engagement"]["views"])
        self.assertEqual(0, items[2]["engagement"]["views"])
        self.assertEqual(0, items[3]["engagement"]["views"])


class TestInstagramOssFallbackErrorPrecedence(unittest.TestCase):
    def test_scrapecreators_error_keeps_priority_over_oss_error_when_token_set(self):
        from unittest.mock import patch
        from lib import instagram, shortform_oss

        sc_error = "HTTPError: HTTP 402: Payment Required"
        with patch.object(instagram, "search_instagram", return_value={"items": [], "error": sc_error}), \
             patch.object(shortform_oss, "search", return_value={"items": [], "error": "OSS yt-dlp failed"}):
            out = instagram.search_and_enrich(
                "widget", "2026-07-01", "2026-07-31", depth="quick", token="sk-test", config={},
            )
        self.assertEqual([], out["items"])
        self.assertEqual(sc_error, out["error"])

    def test_oss_error_surfaces_when_no_token_is_set(self):
        from unittest.mock import patch
        from lib import instagram, shortform_oss

        with patch.object(shortform_oss, "search", return_value={"items": [], "error": "OSS yt-dlp failed"}):
            out = instagram.search_and_enrich(
                "widget", "2026-07-01", "2026-07-31", depth="quick", token=None, config={},
            )
        self.assertEqual([], out["items"])
        self.assertEqual("OSS yt-dlp failed", out["error"])


if __name__ == "__main__":
    unittest.main()
