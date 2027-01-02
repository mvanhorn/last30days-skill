import threading
import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

from lib import tiktok
from lib.tiktok import _parse_items


class TestTikTokAuthorTypeSafety(unittest.TestCase):
    def _make_raw(self, **overrides):
        base = {
            "aweme_id": "1",
            "desc": "test video",
            "share_url": "https://www.tiktok.com/@u/video/1",
            "author": {"unique_id": "testuser"},
            "statistics": {"play_count": 100, "digg_count": 50, "comment_count": 10, "share_count": 5},
        }
        base.update(overrides)
        return base

    def test_author_as_dict(self):
        items = _parse_items([self._make_raw()], "test")
        self.assertEqual("testuser", items[0]["author_name"])

    def test_author_as_string(self):
        items = _parse_items([self._make_raw(author="stringuser")], "test")
        self.assertEqual("stringuser", items[0]["author_name"])

    def test_author_missing(self):
        raw = self._make_raw()
        del raw["author"]
        items = _parse_items([raw], "test")
        self.assertEqual("", items[0]["author_name"])

    def test_author_none(self):
        items = _parse_items([self._make_raw(author=None)], "test")
        self.assertEqual("", items[0]["author_name"])


class TestTikTokStatsZeroPreserved(unittest.TestCase):
    def test_zero_play_count(self):
        raw = {
            "aweme_id": "1",
            "desc": "test",
            "share_url": "https://www.tiktok.com/@u/video/1",
            "author": {"unique_id": "u"},
            "statistics": {"play_count": 0, "digg_count": 0, "comment_count": 0, "share_count": 0},
        }
        items = _parse_items([raw], "test")
        self.assertEqual(0, items[0]["engagement"]["views"])
        self.assertEqual(0, items[0]["engagement"]["likes"])
        self.assertEqual(0, items[0]["engagement"]["comments"])
        self.assertEqual(0, items[0]["engagement"]["shares"])

    def test_stats_missing(self):
        raw = {
            "aweme_id": "1",
            "desc": "test",
            "share_url": "https://www.tiktok.com/@u/video/1",
            "author": {"unique_id": "u"},
        }
        items = _parse_items([raw], "test")
        self.assertIsNone(items[0]["engagement"]["views"])
        self.assertIsNone(items[0]["engagement"]["likes"])
        self.assertIsNone(items[0]["engagement"]["comments"])
        self.assertIsNone(items[0]["engagement"]["shares"])

    def test_missing_individual_counts_stay_missing(self):
        raw = {
            "aweme_id": "1",
            "desc": "test",
            "share_url": "https://www.tiktok.com/@u/video/1",
            "author": {"unique_id": "u"},
            "statistics": {"play_count": 100, "digg_count": None, "comment_count": 10},
        }
        items = _parse_items([raw], "test")
        self.assertEqual(100, items[0]["engagement"]["views"])
        self.assertIsNone(items[0]["engagement"]["likes"])
        self.assertEqual(10, items[0]["engagement"]["comments"])
        self.assertIsNone(items[0]["engagement"]["shares"])

    def test_stats_as_non_dict(self):
        raw = {
            "aweme_id": "1",
            "desc": "test",
            "share_url": "https://www.tiktok.com/@u/video/1",
            "author": {"unique_id": "u"},
            "statistics": "invalid",
        }
        items = _parse_items([raw], "test")
        self.assertIsNone(items[0]["engagement"]["views"])


class TestExpandTikTokQueries(unittest.TestCase):
    """Tests for expand_tiktok_queries() multi-query generation."""

    def test_default_depth_returns_two_plus_queries(self):
        from lib.tiktok import expand_tiktok_queries
        queries = expand_tiktok_queries("Kanye West", "default")
        self.assertGreaterEqual(len(queries), 2)
        # Breaking_news intent should include reaction/edit variant
        variant_found = any(
            "reaction" in q.lower() or "edit" in q.lower() or "trend" in q.lower()
            for q in queries
        )
        self.assertTrue(variant_found, f"Expected reaction/edit/trend variant: {queries}")

    def test_product_intent_includes_review_variant(self):
        from lib.tiktok import expand_tiktok_queries
        # "best laptop for coding" triggers the product intent (best .* for pattern)
        queries = expand_tiktok_queries("best laptop for coding", "deep")
        variant_found = any(
            "review" in q.lower() or "haul" in q.lower() or "unboxing" in q.lower()
            for q in queries
        )
        self.assertTrue(variant_found, f"Expected review/haul/unboxing variant: {queries}")

    def test_quick_depth_returns_one_query(self):
        from lib.tiktok import expand_tiktok_queries
        queries = expand_tiktok_queries("Kanye West", "quick")
        self.assertEqual(len(queries), 1)


class TestTikTokCommentsGate(unittest.TestCase):
    def test_gate_requires_key_and_token(self):
        from lib import env
        self.assertFalse(env.is_tiktok_comments_available({}))
        self.assertFalse(env.is_tiktok_comments_available(
            {"SCRAPECREATORS_API_KEY": "k"}
        ))
        self.assertFalse(env.is_tiktok_comments_available(
            {"INCLUDE_SOURCES": "tiktok_comments"}
        ))
        self.assertTrue(env.is_tiktok_comments_available(
            {"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "tiktok,tiktok_comments"}
        ))

    def test_gate_case_matches_youtube_pattern(self):
        from lib import env
        # Matches the existing youtube_comments behaviour — plain substring match via _parse_include_sources.
        self.assertTrue(env.is_tiktok_comments_available(
            {"SCRAPECREATORS_API_KEY": "k", "INCLUDE_SOURCES": "TIKTOK,TIKTOK_COMMENTS"}
        ))


class TestTikTokEnrichWithComments(unittest.TestCase):
    def test_empty_items_returns_empty(self):
        from lib import tiktok
        self.assertEqual([], tiktok.enrich_with_comments([], token="k"))

    def test_missing_token_is_noop(self):
        from lib import tiktok
        items = [{"video_id": "1", "url": "https://www.tiktok.com/@u/video/1", "engagement": {"views": 100}}]
        result = tiktok.enrich_with_comments(items, token="")
        self.assertNotIn("top_comments", result[0])

    def test_fetch_post_comments_parses_sc_response(self):
        from unittest.mock import patch
        from lib import tiktok

        fake_sc_response = {
            "comments": [
                {"text": "meh", "user": {"nickname": "Bob"},
                 "digg_count": 3, "create_time": 1709251300},
                {"text": "loved it", "user": {"nickname": "Alice"},
                 "digg_count": 420, "create_time": 1709251200},
                {"text": "useful", "user": {"nickname": "Carol"},
                 "digg_count": 80, "create_time": 1709251300},
                {"text": "", "user": {"nickname": "Skip"},
                 "digg_count": 999, "create_time": 1709251400},
            ],
            "total": 4,
        }

        with patch.object(tiktok.http, "get", return_value=fake_sc_response):
            out = tiktok._fetch_post_comments(
                "https://www.tiktok.com/@u/video/1",
                token="k",
                max_comments=5,
            )
        # Empty-text comment dropped; rest sorted desc by digg_count.
        self.assertEqual([c["text"] for c in out], ["loved it", "useful", "meh"])
        self.assertEqual("loved it", out[0]["text"])
        self.assertEqual(420, out[0]["digg_count"])
        self.assertEqual("Alice", out[0]["author"])
        self.assertEqual("2024-03-01", out[0]["date"])
        self.assertEqual([c["digg_count"] for c in out], [420, 80, 3])
        capped_response = {"comments": fake_sc_response["comments"][:3]}
        with patch.object(tiktok.http, "get", return_value=capped_response):
            capped = tiktok._fetch_post_comments(
                "https://www.tiktok.com/@u/video/1", token="k", max_comments=1,
            )
        self.assertEqual([c["text"] for c in capped], ["loved it"])

    def test_fetch_post_comments_prefers_unique_id_over_nickname(self):
        """Author prefers unique_id (@handle) over nickname (display name)."""
        from unittest.mock import patch
        from lib import tiktok

        fake_sc_response = {
            "comments": [
                {"text": "first", "user": {"unique_id": "moosanoormahomed", "nickname": "Moosa Noormahomed"},
                 "digg_count": 3986, "create_time": 1709251200},
                {"text": "second", "user": {"nickname": "Muna9e"},  # no unique_id, falls back to nickname
                 "digg_count": 925, "create_time": 1709251300},
                {"text": "third", "user": {},  # neither - empty string
                 "digg_count": 100, "create_time": 1709251400},
            ],
            "total": 3,
        }

        with patch.object(tiktok.http, "get", return_value=fake_sc_response):
            out = tiktok._fetch_post_comments(
                "https://www.tiktok.com/@u/video/1",
                token="k",
                max_comments=5,
            )
        self.assertEqual(3, len(out))
        # unique_id wins over nickname when both present
        self.assertEqual("moosanoormahomed", out[0]["author"])
        # nickname used when unique_id missing
        self.assertEqual("Muna9e", out[1]["author"])
        # both missing → empty string, comment still included
        self.assertEqual("", out[2]["author"])

    def test_fetch_post_comments_swallows_http_error(self):
        from unittest.mock import patch
        from lib import tiktok

        with patch.object(tiktok.http, "get", side_effect=Exception("429 rate limit")):
            out = tiktok._fetch_post_comments(
                "https://www.tiktok.com/@u/video/1",
                token="k",
                max_comments=5,
            )
        self.assertEqual([], out)

    def test_enrich_attaches_top_comments_to_top_ranked_items(self):
        from unittest.mock import patch
        from lib import tiktok

        items = [
            {"video_id": "low", "url": "https://www.tiktok.com/@u/video/low",
             "engagement": {"views": 10, "likes": 1, "comments": 0}},
            {"video_id": "high", "url": "https://www.tiktok.com/@u/video/high",
             "engagement": {"views": 10000, "likes": 500, "comments": 30}},
            {"video_id": "mid", "url": "https://www.tiktok.com/@u/video/mid",
             "engagement": {"views": 1000, "likes": 50, "comments": 5}},
        ]
        with patch.object(tiktok, "_fetch_post_comments") as mock_fetch:
            mock_fetch.return_value = [
                {"author": "A", "text": "fire", "digg_count": 100, "date": "2024-03-01"}
            ]
            tiktok.enrich_with_comments(items, token="k", max_posts=2)
        # High and mid get comments; low does not.
        by_id = {i["video_id"]: i for i in items}
        self.assertIn("top_comments", by_id["high"])
        self.assertIn("top_comments", by_id["mid"])
        self.assertNotIn("top_comments", by_id["low"])

class TestTikTokPublicComments(unittest.TestCase):
    """Keyless top comments from TikTok's public web endpoint."""

    PAYLOAD = {"comments": [
        {"text": "second", "user": {"unique_id": "b"}, "digg_count": 8, "create_time": 1795252597},
        {"text": "first", "user": {"unique_id": "a"}, "digg_count": 11, "create_time": 1795252597},
        {"text": "mine", "user": {"unique_id": "Dev"}, "digg_count": 2, "create_time": 1795252597},
    ], "total": 3}

    def test_request_shape_carries_the_post_id_and_no_key(self):
        from unittest.mock import patch
        from lib import tiktok

        with patch.object(tiktok.http, "get", return_value=self.PAYLOAD) as get:
            out = tiktok._fetch_public_comments(
                "https://www.tiktok.com/@dev/video/7710485679641267469?lang=en", creator="dev",
            )
        url = get.call_args[0][0]
        kwargs = get.call_args[1]
        self.assertEqual("https://www.tiktok.com/api/comment/list/", url)
        self.assertEqual("7710485679641267469", kwargs["params"]["aweme_id"])
        self.assertNotIn("x-api-key", {k.lower() for k in kwargs["headers"]})
        self.assertEqual(["first", "second", "mine"], [c["text"] for c in out])
        self.assertEqual("a", out[0]["author"])
        self.assertEqual([False, False, True], [c["is_uploader"] for c in out])

    def test_url_without_a_post_id_makes_no_request(self):
        from unittest.mock import patch
        from lib import tiktok

        with patch.object(tiktok.http, "get") as get:
            self.assertEqual([], tiktok._fetch_public_comments("https://www.tiktok.com/@dev"))
        get.assert_not_called()

    def test_provider_errors_and_odd_payloads_yield_nothing(self):
        from unittest.mock import patch
        from lib import tiktok

        url = "https://www.tiktok.com/@dev/video/7710485679641267469"
        with patch.object(tiktok.http, "get", side_effect=Exception("403")):
            self.assertEqual([], tiktok._fetch_public_comments(url))
        for payload in ({}, {"comments": None}, {"status_code": 10201}, {"comments": ["x", None]}):
            with patch.object(tiktok.http, "get", return_value=payload):
                self.assertEqual([], tiktok._fetch_public_comments(url))

    def test_public_failures_stay_out_of_the_run_record(self):
        from unittest.mock import patch
        from lib import http, tiktok

        def blocked(*_a, **_k):
            http._raise(http.HTTPError("HTTP 403", status_code=403))

        with http.capture_failures() as run_failures, \
             patch.object(tiktok.http, "get", side_effect=blocked):
            out = tiktok._fetch_public_comments(
                "https://www.tiktok.com/@dev/video/7710485679641267469")
        self.assertEqual([], out)
        self.assertEqual([], run_failures)

    def test_public_enrich_uses_the_public_endpoint_without_a_token(self):
        from unittest.mock import patch
        from lib import tiktok

        items = [{"video_id": "1", "url": "https://www.tiktok.com/@u/video/7710485679641267469",
                  "author_name": "u", "engagement": {"views": 100}}]
        with patch.object(tiktok, "_fetch_post_comments") as paid, \
             patch.object(tiktok, "_fetch_public_comments",
                          return_value=[{"author": "a", "text": "hi", "digg_count": 9, "date": ""}]) as free:
            tiktok.enrich_with_comments(items, token="", public=True)
        paid.assert_not_called()
        free.assert_called_once()
        self.assertEqual("hi", items[0]["top_comments"][0]["text"])


class TestTikTokArabicTopicEncoding(unittest.TestCase):
    """Regression for issue #817 across the TikTok search path."""

    def _sent_url(self, mock_urlopen) -> str:
        return mock_urlopen.call_args[0][0].full_url

    @patch("lib.http.urllib.request.urlopen")
    def test_arabic_topic_returns_success_with_ascii_encoded_url(self, mock_urlopen):
        from lib.tiktok import search_tiktok
        resp = MagicMock()
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)
        resp.read.return_value = b'{"search_item_list": []}'
        resp.status = 200
        mock_urlopen.return_value = resp

        topic = "اسعار التمريض المنزلي السعودية"
        result = search_tiktok(
            topic,
            "2026-06-01",
            "2026-07-13",
            depth="quick",
            token="dummy-key",
        )
        self.assertNotIn("error", result)
        sent_url = self._sent_url(mock_urlopen)
        sent_url.encode("ascii")
        self.assertEqual(parse_qs(urlsplit(sent_url).query)["query"], [topic])


class TestTikTokBudget(unittest.TestCase):
    def test_expired_or_cancelled_search_starts_no_requests(self):
        cancel = threading.Event()
        cancel.set()
        for budget in ({"deadline": 99.0}, {"cancel": cancel}):
            with self.subTest(budget=budget), \
                 patch("lib.tiktok.time.monotonic", return_value=100.0), \
                 patch.object(tiktok.http, "get") as get:
                result = tiktok.search_and_enrich(
                    "travel", "2026-10-01", "2026-10-21", token="dummy-key",
                    hashtags=["travel"], creators=["traveler"], **budget,
                )
            self.assertEqual(result, {"items": [], "error": tiktok.BUDGET_ERROR})
            get.assert_not_called()

    def test_cancellation_keeps_video_and_skips_remaining_requests(self):
        cancel = threading.Event()

        def first_response(*args, **kwargs):
            cancel.set()
            return {"aweme_list": [{
                "aweme_id": "1", "desc": "travel storytelling",
                "author": {"unique_id": "traveler"},
            }]}

        with patch.object(tiktok.http, "get", side_effect=first_response) as get:
            result = tiktok.search_and_enrich(
                "travel", "2026-10-01", "2026-10-21", token="dummy-key",
                hashtags=["travel", "unused"], creators=["traveler"], cancel=cancel,
            )
        self.assertEqual([item["video_id"] for item in result["items"]], ["1"])
        self.assertEqual(result["error"], tiktok.BUDGET_ERROR)
        get.assert_called_once()
        self.assertIs(get.call_args.kwargs["cancel"], cancel)

    def test_transcript_timeout_keeps_earlier_captions_and_videos(self):
        raw = [{"aweme_id": str(i), "desc": f"travel video {i}",
                "author": {"unique_id": "traveler"}} for i in range(6)]
        four_started = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        in_flight = 0
        all_finished = threading.Event()
        all_finished.set()
        transcript_urls: list[str] = []

        def fake_get(url, **kwargs):
            nonlocal in_flight
            if not url.endswith("/video/transcript"):
                return {"search_item_list": [{"aweme_info": item} for item in raw]}
            video_url = kwargs["params"]["url"]
            with lock:
                transcript_urls.append(video_url)
                in_flight += 1
                all_finished.clear()
            try:
                if video_url.endswith("/video/0"):
                    return {"transcript": "first spoken caption"}
                if video_url.endswith("/video/4"):
                    four_started.set()
                    release.wait(2.0)
                    return {"transcript": "too late"}
                if video_url.endswith("/video/1"):
                    assert four_started.wait(2.0)
                    raise tiktok.http.DeadlineExceeded()
                release.wait(2.0)
                return {"transcript": "too late"}
            finally:
                with lock:
                    in_flight -= 1
                    if in_flight == 0:
                        all_finished.set()

        try:
            with patch("lib.tiktok.time.monotonic", return_value=100.0), \
                 patch.object(tiktok, "expand_tiktok_queries", return_value=["travel"]), \
                 patch.object(tiktok.http, "get", side_effect=fake_get) as get:
                result = tiktok.search_and_enrich(
                    "travel", "2026-10-01", "2026-10-21", depth="deep",
                    token="dummy-key", deadline=110.0,
                )
        finally:
            release.set()
            assert all_finished.wait(2.0)

        self.assertEqual(len(result["items"]), 6)
        self.assertEqual(result["error"], tiktok.BUDGET_ERROR)
        self.assertEqual([item["caption_snippet"] for item in result["items"]], [
            "first spoken caption",
            "travel video 1",
            "travel video 2",
            "travel video 3",
            "travel video 4",
            "travel video 5",
        ])
        self.assertFalse(any(u.endswith("/video/5") for u in transcript_urls))
        self.assertTrue(all(call.kwargs["deadline_monotonic"] == 110.0
                            for call in get.call_args_list))

    def test_later_keyword_timeout_keeps_deduplicated_results(self):
        raw = [{"aweme_id": str(i), "desc": f"travel video {i}",
                "author": {"unique_id": "traveler"},
                "statistics": {"play_count": i * 100}} for i in range(2)]
        with patch("lib.tiktok.time.monotonic", return_value=100.0), \
             patch.object(tiktok, "expand_tiktok_queries", return_value=["one", "two", "unused"]), \
             patch.object(tiktok.http, "get", side_effect=[
                 {"search_item_list": [{"aweme_info": item} for item in raw + raw]},
                 tiktok.http.DeadlineExceeded(),
             ]) as get:
            result = tiktok.search_and_enrich(
                "travel", "2026-10-01", "2026-10-21", token="dummy-key", deadline=110.0,
            )
        self.assertEqual([item["video_id"] for item in result["items"]], ["1", "0"])
        self.assertEqual(result["error"], tiktok.BUDGET_ERROR)
        self.assertEqual(get.call_count, 2)

    def test_comment_enrichment_skips_expired_or_cancelled_budget(self):
        cancel = threading.Event()
        cancel.set()
        items = [{"video_id": "1", "url": "https://www.tiktok.com/@u/video/1"}]
        for budget in ({"deadline": 99.0}, {"cancel": cancel}):
            with self.subTest(budget=budget), \
                 patch("lib.tiktok.time.monotonic", return_value=100.0), \
                 patch.object(tiktok.http, "get") as get, \
                 self.assertRaises(tiktok.http.DeadlineExceeded):
                tiktok.enrich_with_comments(items, token="dummy-key", **budget)
            get.assert_not_called()
            self.assertNotIn("top_comments", items[0])


class TestTikTokEnrichmentWindow(unittest.TestCase):
    old = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
    recent = int(datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp())

    def video(self, vid, views, timestamp=None):
        raw = {"aweme_id": vid, "share_url": f"https://www.tiktok.com/@u/video/{vid}",
               "statistics": {"play_count": views}}
        if timestamp is not None:
            raw["create_time"] = timestamp
        return raw

    def search(self, hashtag=(), creator=(), keyword=()):
        transcripts = []

        def fake(url, *, params, **kwargs):
            if url.endswith("/search/hashtag"):
                return {"aweme_list": hashtag}
            if url.endswith("/v3/tiktok/profile/videos"):
                return {"aweme_list": creator}
            if url.endswith("/search/keyword"):
                return {"search_item_list": [{"aweme_info": video} for video in keyword]}
            if url.endswith("/video/transcript"):
                transcripts.append(params["url"])
                return {"transcript": "spoken words"}
            self.fail(f"Unexpected URL {url}")

        with patch.object(tiktok.http, "get", side_effect=fake):
            result = tiktok.search_and_enrich(
                "topic", "2026-11-15", "2026-12-15", depth="quick", token="dummy-key",
                hashtags=["topic"], creators=["u"],
            )
        return result["items"], transcripts

    def test_old_hashtag_hits_do_not_take_keyword_transcript_slots(self):
        old = [self.video(str(i), 5_000_000, self.old) for i in range(5)]
        # ID 4 also appears with an in-window date in the keyword response.
        recent = [self.video(str(i), 20_000, self.recent) for i in range(4, 9)]
        items, transcripts = self.search(hashtag=old, keyword=recent)
        self.assertEqual(len(transcripts), 3)
        self.assertTrue(set(transcripts) <= {video["share_url"] for video in recent})
        self.assertEqual({item["video_id"] for item in items}, {v["aweme_id"] for v in recent})
        self.assertTrue(all(item["date"] == "2026-12-10" for item in items))

    def test_old_keyword_hits_do_not_take_hashtag_transcript_slots(self):
        recent = self.video("4", 100, self.recent)
        old = [self.video(str(i), 5_000_000, self.old) for i in (1, 2, 3)]
        items, transcripts = self.search(hashtag=[recent], keyword=old)
        self.assertEqual(transcripts, [recent["share_url"]])
        self.assertEqual([item["video_id"] for item in items], ["4"])

    def test_undated_keyword_video_is_kept_as_a_fallback(self):
        undated = self.video("undated", 10)
        for keyword in ([undated], [self.video("old", 5000, self.old), undated]):
            with self.subTest(keyword=keyword):
                items, transcripts = self.search(keyword=keyword)
                self.assertEqual(transcripts, [undated["share_url"]])
                self.assertEqual([item["video_id"] for item in items], ["undated"])

    def test_in_window_keyword_hit_takes_precedence_over_undated_hits(self):
        recent = self.video("recent", 10, self.recent)
        items, transcripts = self.search(keyword=[self.video("undated", 5000), recent])
        self.assertEqual(transcripts, [recent["share_url"]])
        self.assertEqual([item["video_id"] for item in items], ["recent"])

    def test_creator_videos_are_filtered_by_date(self):
        items, _ = self.search(creator=[
            self.video("old", 5000, self.old), self.video("recent", 10, self.recent),
        ])
        self.assertEqual([item["video_id"] for item in items], ["recent"])

    def test_undated_hashtag_video_is_kept(self):
        items, _ = self.search(hashtag=[self.video("undated", 10)])
        self.assertEqual([item["video_id"] for item in items], ["undated"])

    def test_fetch_captions_isolates_http_400_from_outer_capture_failures(self):
        from lib import http

        def bad_request(*_args, **_kwargs):
            http._raise(http.HTTPError("HTTP 400", status_code=400))

        items = [{
            "video_id": "v1",
            "url": "https://www.tiktok.com/@u/video/1",
            "text": "baseline caption",
        }]
        with http.capture_failures() as outer_failures, \
             patch.object(tiktok.http, "get", side_effect=bad_request):
            captions = tiktok.fetch_captions(items, token="dummy-key", depth="quick")

        self.assertEqual(captions, {"v1": "baseline caption"})
        self.assertEqual(outer_failures, [])


if __name__ == "__main__":
    unittest.main()
