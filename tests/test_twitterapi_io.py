import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lib import health
from lib import http as http_mod
from lib import twitterapi_io
from lib.twitterapi_io import (
    DEPTH_CONFIG,
    _parse_tweet,
    expand_twitterapi_queries,
    max_pages_for,
    parse_twitterapi_response,
    search_twitterapi,
)


def _tweet(tid, handle="someone", text="tweet about the topic", created="Wed Jun 10 12:00:00 +0000 2026", **extra):
    tweet = {
        "type": "tweet",
        "id": str(tid),
        "url": f"https://x.com/{handle}/status/{tid}",
        "text": text,
        "createdAt": created,
        "likeCount": 3,
        "retweetCount": 1,
        "replyCount": 0,
        "quoteCount": 0,
        "viewCount": 100,
        "bookmarkCount": 0,
        "author": {"userName": handle, "name": "Some One"},
    }
    tweet.update(extra)
    return tweet


def _page(tweets, next_cursor="", has_next=False):
    return {"tweets": tweets, "has_next_page": has_next, "next_cursor": next_cursor}


def _query_of(call):
    return parse_qs(urlsplit(call.args[0]).query)


class TestExpandQueries(unittest.TestCase):
    def test_depth_caps(self):
        self.assertEqual(1, len(expand_twitterapi_queries("latest trends in AI agents", "quick")))
        self.assertLessEqual(len(expand_twitterapi_queries("multi-agent systems research", "default")), 2)
        self.assertLessEqual(len(expand_twitterapi_queries("best AI coding assistants 2026", "deep")), 3)

    def test_matches_xquik_variants(self):
        from lib.xquik import expand_xquik_queries
        for depth in ("quick", "default", "deep"):
            topic = "best AI coding assistants 2026"
            self.assertEqual(expand_xquik_queries(topic, depth), expand_twitterapi_queries(topic, depth))

    def test_depth_config_shape(self):
        for depth in ("quick", "default", "deep"):
            self.assertIn("limit", DEPTH_CONFIG[depth])
            self.assertIn("queries", DEPTH_CONFIG[depth])
        self.assertGreater(DEPTH_CONFIG["deep"]["limit"], DEPTH_CONFIG["quick"]["limit"])


class TestParseTweet(unittest.TestCase):
    def test_valid_tweet(self):
        item = _parse_tweet(_tweet("123456", handle="testuser", text="AI agents are here",
                                   likeCount=42, retweetCount=10, replyCount=5,
                                   quoteCount=2, viewCount=5000, bookmarkCount=8), 0, "AI agents")
        self.assertIsNotNone(item)
        self.assertEqual("TA1", item["id"])
        self.assertEqual("https://x.com/testuser/status/123456", item["url"])
        self.assertEqual("testuser", item["author_handle"])
        self.assertEqual("2026-06-10", item["date"])
        self.assertEqual(
            {"likes": 42, "reposts": 10, "replies": 5, "quotes": 2, "views": 5000, "bookmarks": 8},
            item["engagement"],
        )
        self.assertGreater(item["relevance"], 0)

    def test_reads_userName_not_username(self):
        tweet = _tweet("1")
        tweet["author"] = {"username": "wrongfield"}
        self.assertIsNone(_parse_tweet(tweet, 0, "q"))

    def test_url_rebuilt_from_validated_fields(self):
        item = _parse_tweet(_tweet("77", handle="@real", url="https://evil.example/x"), 0, "q")
        self.assertEqual("https://x.com/real/status/77", item["url"])

    def test_invalid_handle_or_id_rejected(self):
        self.assertIsNone(_parse_tweet(_tweet("12", handle="bad handle!"), 0, "q"))
        self.assertIsNone(_parse_tweet(_tweet("12abc"), 0, "q"))
        self.assertIsNone(_parse_tweet({"id": "1", "text": "x"}, 0, "q"))

    def test_date_formats(self):
        self.assertEqual("2026-12-02", _parse_tweet(_tweet("1", created="Wed Dec 02 23:49:08 +0000 2026"), 0, "q")["date"])
        self.assertEqual("2026-03-15", _parse_tweet(_tweet("1", created="2026-03-15T12:00:00Z"), 0, "q")["date"])
        self.assertIsNone(_parse_tweet(_tweet("1", created="not a date"), 0, "q")["date"])

    def test_window_filter(self):
        window = ("2026-06-01", "2026-06-30")
        self.assertIsNotNone(_parse_tweet(_tweet("1", created="Mon Jun 01 00:00:01 +0000 2026"), 0, "q", window=window))
        self.assertIsNone(_parse_tweet(_tweet("1", created="Sun May 31 23:59:59 +0000 2026"), 0, "q", window=window))
        self.assertIsNone(_parse_tweet(_tweet("1", created="Wed Jul 01 00:00:00 +0000 2026"), 0, "q", window=window))

    def test_bad_engagement_and_truncation(self):
        item = _parse_tweet(_tweet("1", text="A" * 600, likeCount=None, viewCount="n/a"), 0, "q")
        self.assertIsNone(item["engagement"]["likes"])
        self.assertIsNone(item["engagement"]["views"])
        self.assertEqual(500, len(item["text"]))

    def test_leading_mentions_and_normalize(self):
        from lib import normalize
        item = _parse_tweet(_tweet("1", text="@jack hi there"), 0, "topic")
        self.assertEqual(["jack"], item["mentioned_handles"])
        normalized = normalize.normalize_source_items("twitterapi", [item], "2026-05-19", "2026-06-18")
        self.assertEqual(["jack"], normalized[0].metadata.get("mentioned_handles"))


class TestParseResponse(unittest.TestCase):
    def test_extract(self):
        self.assertEqual([{"id": "a"}], parse_twitterapi_response({"items": [{"id": "a"}]}))
        self.assertEqual([], parse_twitterapi_response({}))
        self.assertEqual([], parse_twitterapi_response({"items": "x"}))
        self.assertEqual([], parse_twitterapi_response(None))


class TestPagination(unittest.TestCase):
    def test_page_cap(self):
        self.assertEqual(2, max_pages_for(10))
        self.assertEqual(2, max_pages_for(20))
        self.assertEqual(3, max_pages_for(40))
        self.assertEqual(2, max_pages_for(0))

    def test_request_shape(self):
        with patch("lib.twitterapi_io.http.get", return_value=_page([_tweet(1)])) as m:
            search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        call = m.call_args
        url = call.args[0]
        self.assertTrue(url.startswith("https://api.twitterapi.io/twitter/tweet/advanced_search?"))
        qs = _query_of(call)
        self.assertEqual(["Top"], qs["queryType"])
        self.assertNotIn("cursor", qs)
        self.assertIn("since:2026-05-19", qs["query"][0])
        self.assertIn("until:", qs["query"][0])
        self.assertEqual({"X-API-Key": "k"}, call.kwargs["headers"])

    def test_follows_cursor_until_limit(self):
        # quick limit is 10; first page has 6 usable, second page fills the rest.
        page1 = _page([_tweet(i) for i in range(1, 7)], next_cursor="c1", has_next=True)
        page2 = _page([_tweet(i) for i in range(7, 20)], next_cursor="c2", has_next=True)
        with patch("lib.twitterapi_io.http.get", side_effect=[page1, page2]) as m:
            result = search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        self.assertEqual(2, m.call_count)
        self.assertEqual(["c1"], _query_of(m.call_args_list[1])["cursor"])
        self.assertEqual(10, len(result["items"]))
        self.assertEqual([f"TA{i}" for i in range(1, 11)], [it["id"] for it in result["items"]])
        self.assertNotIn("error", result)

    def test_page_cap_stops_pagination(self):
        # Every page is filtered out by the window, so only the page cap stops it.
        stale = _page([_tweet(1, created="Mon Jan 05 00:00:00 +0000 2026")], next_cursor="c", has_next=True)
        pages = [dict(stale, next_cursor=f"c{i}") for i in range(10)]
        with patch("lib.twitterapi_io.http.get", side_effect=pages) as m:
            result = search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        self.assertEqual(max_pages_for(DEPTH_CONFIG["quick"]["limit"]), m.call_count)
        self.assertEqual([], result["items"])

    def test_stops_without_next_page_or_on_repeated_cursor(self):
        with patch("lib.twitterapi_io.http.get", return_value=_page([_tweet(1)], next_cursor="c", has_next=False)) as m:
            search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        self.assertEqual(1, m.call_count)
        same = _page([_tweet(1)], next_cursor="same", has_next=True)
        with patch("lib.twitterapi_io.http.get", side_effect=[same, same, same]) as m:
            twitterapi_io._execute_search(
                "q", 40, "k", label="q", id_prefix="TA", seen_ids=set(), relevance_query="q",
            )
        self.assertEqual(2, m.call_count)

    def test_later_page_error_keeps_earlier_items(self):
        page1 = _page([_tweet(i) for i in range(1, 4)], next_cursor="c1", has_next=True)
        with patch("lib.twitterapi_io.http.get",
                   side_effect=[page1, http_mod.HTTPError("HTTP 503", status_code=503)]):
            result = search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        self.assertEqual(3, len(result["items"]))
        self.assertNotIn("error", result)

    def test_later_page_auth_error_is_fatal(self):
        page1 = _page([_tweet(1)], next_cursor="c1", has_next=True)
        with patch("lib.twitterapi_io.http.get",
                   side_effect=[page1, http_mod.HTTPError("Unauthorized", status_code=401)]):
            result = search_twitterapi("rust", "2026-05-19", "2026-06-18", depth="quick", token="k")
        self.assertEqual({"items": [], "error": "twitterapi.io auth failed (401)"}, result)

    def test_deduplicates_across_queries(self):
        page = _page([_tweet(1), _tweet(2)])
        with patch("lib.twitterapi_io.expand_twitterapi_queries", return_value=["topic one", "topic two"]), \
                patch("lib.twitterapi_io.http.get", side_effect=[page, page]):
            result = search_twitterapi("topic", "2026-05-19", "2026-06-18", depth="default", token="k")
        self.assertEqual(2, len(result["items"]))


class TestErrors(unittest.TestCase):
    def test_no_token(self):
        result = search_twitterapi("t", "2026-01-01", "2026-03-01", token="")
        self.assertEqual([], result["items"])
        self.assertIn("TWITTERAPI_IO_API_KEY", result["error"])

    def test_401_and_403_fatal(self):
        for status in (401, 403):
            with patch("lib.twitterapi_io.http.get",
                       side_effect=http_mod.HTTPError("Unauthorized", status_code=status)) as m:
                result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="deep", token="bad")
            self.assertEqual(f"twitterapi.io auth failed ({status})", result["error"])
            self.assertEqual(1, m.call_count)

    def test_402_payment_required(self):
        with patch("lib.twitterapi_io.http.get",
                   side_effect=http_mod.HTTPError("Payment Required", status_code=402)):
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", token="unpaid")
        self.assertEqual("twitterapi.io key unpaid: payment required (402)", result["error"])
        self.assertEqual(health.PAYMENT_REQUIRED, http_mod.classify_failure(message=result["error"]))

    @patch("lib.env.x_backend_chain", return_value=["twitterapi"])
    @patch("lib.twitterapi_io.http.get")
    def test_402_yields_payment_required_source_outcome(self, mock_get, _chain):
        from lib import pipeline, schema
        mock_get.side_effect = http_mod.HTTPError("Payment Required", status_code=402)
        sq = schema.SubQuery(label="primary", search_query="q", ranking_query="q?", sources=["x"])
        runtime = schema.ProviderRuntime(
            reasoning_provider="mock", planner_model="mock", rerank_model="mock",
            x_search_backend=None,
        )
        with self.assertRaises(pipeline.SourceRunError) as ctx:
            pipeline._retrieve_stream(
                topic="q", subquery=sq, source="x", config={"TWITTERAPI_IO_API_KEY": "k"},
                depth="default", date_range=("2026-05-19", "2026-06-18"),
                runtime=runtime, mock=False,
            )
        self.assertEqual(health.PAYMENT_REQUIRED, ctx.exception.outcome_state)

    def test_429_stops_remaining_queries(self):
        with patch("lib.twitterapi_io.expand_twitterapi_queries", return_value=["a b", "c d", "e f"]), \
                patch("lib.twitterapi_io.http.get",
                      side_effect=http_mod.HTTPError("HTTP 429: Too Many Requests", status_code=429)) as m:
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="deep", token="k")
        self.assertEqual(1, m.call_count)
        self.assertEqual(1, m.call_args.kwargs["max_429_retries"])
        self.assertEqual([], result["items"])
        self.assertIn("429", result["error"])

    def test_failure_state_specificity_picks_rate_limit_over_unreachable(self):
        with patch("lib.twitterapi_io.expand_twitterapi_queries", return_value=["a b", "c d"]), \
                patch("lib.twitterapi_io.http.get",
                      side_effect=[OSError("connection reset"),
                                   http_mod.HTTPError("HTTP 429: Too Many Requests", status_code=429)]):
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="default", token="k")
        self.assertIn("429", result["error"])

    def test_schema_drift_reported(self):
        with patch("lib.twitterapi_io.http.get", return_value={"tweets": "nope"}):
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="quick", token="k")
        self.assertIn("no tweets array", result["error"])
        with patch("lib.twitterapi_io.http.get", return_value={"status": "error", "msg": "x"}):
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="quick", token="k")
        self.assertEqual([], result["items"])
        self.assertIn("no tweets array", result["error"])
        with patch("lib.twitterapi_io.http.get", return_value=["not", "a", "dict"]):
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", depth="quick", token="k")
        self.assertIn("unexpected payload", result["error"])

    def test_deadline_and_cancel_skip_queries(self):
        with patch("lib.twitterapi_io.http.get") as m:
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", token="k",
                                       deadline=time.monotonic() - 1)
        m.assert_not_called()
        self.assertIn("cancelled or timed out", result["error"])
        cancel = threading.Event()
        cancel.set()
        with patch("lib.twitterapi_io.http.get") as m:
            result = search_twitterapi("t", "2026-01-01", "2026-03-01", token="k", cancel=cancel)
        m.assert_not_called()
        self.assertIn("cancelled or timed out", result["error"])

    def test_deadline_passed_to_transport(self):
        deadline = time.monotonic() + 60
        with patch("lib.twitterapi_io.http.get", return_value=_page([])) as m:
            search_twitterapi("t", "2026-01-01", "2026-03-01", depth="quick", token="k", deadline=deadline)
        self.assertEqual(deadline, m.call_args.kwargs["deadline_monotonic"])


class TestSanitising(unittest.TestCase):
    def test_operators_in_topic_are_dropped(self):
        with patch("lib.twitterapi_io.expand_twitterapi_queries",
                   return_value=['rust from:attacker -lang:en "async'] ), \
                patch("lib.twitterapi_io.http.get", return_value=_page([])) as m:
            search_twitterapi("t", "2026-05-19", "2026-06-18", depth="quick", token="k")
        query = _query_of(m.call_args)["query"][0]
        self.assertNotIn("from:attacker", query)
        self.assertNotIn("-lang", query)
        self.assertTrue(query.startswith("rust async since:2026-05-19"))

    def test_empty_after_sanitising_is_skipped(self):
        with patch("lib.twitterapi_io.expand_twitterapi_queries", return_value=["from:x"]), \
                patch("lib.twitterapi_io.http.get") as m:
            result = search_twitterapi("t", "2026-05-19", "2026-06-18", depth="quick", token="k")
        m.assert_not_called()
        self.assertEqual({"items": []}, result)


class TestHandleLanes(unittest.TestCase):
    def test_from_lane_query_shape(self):
        with patch("lib.twitterapi_io.http.get", return_value=_page([_tweet(1, handle="elonmusk")])) as m:
            items = twitterapi_io.search_handles(["@ElonMusk", "elonmusk"], "rockets", "2026-05-19", "2026-06-18", token="k")
        self.assertEqual(1, m.call_count)  # case-insensitive handle dedupe
        query = _query_of(m.call_args)["query"][0]
        self.assertTrue(query.startswith("from:ElonMusk since:2026-05-19"))
        self.assertNotIn("rockets", query)
        self.assertEqual("TF1", items[0]["id"])

    def test_no_token_or_handles(self):
        self.assertEqual([], twitterapi_io.search_handles(["a"], "t", "2026-05-19", "2026-06-18", token=""))
        self.assertEqual([], twitterapi_io.search_mentions([], "2026-05-19", "2026-06-18", token="k"))

    def test_invalid_handles_skipped(self):
        with patch("lib.twitterapi_io.http.get") as m:
            items = twitterapi_io.search_handles(["bad handle", None, "x" * 40], "t", "2026-05-19", "2026-06-18", token="k")
        m.assert_not_called()
        self.assertEqual([], items)

    def test_item_ids_unique_across_handles(self):
        responses = [_page([_tweet(1, handle="h1")]), _page([_tweet(2, handle="h2")])]
        with patch("lib.twitterapi_io.http.get", side_effect=responses):
            items = twitterapi_io.search_handles(["h1", "h2"], "t", "2026-05-19", "2026-06-18", token="k")
        self.assertEqual(["TF1", "TF2"], [it["id"] for it in items])

    def test_transient_failures_reported_and_next_handle_runs(self):
        failures: list[str] = []
        responses = [http_mod.HTTPError("HTTP 429: Too Many Requests", status_code=429), _page([_tweet(2, handle="h2")])]
        with patch("lib.twitterapi_io.http.get", side_effect=responses):
            items = twitterapi_io.search_handles(["h1", "h2"], "t", "2026-05-19", "2026-06-18",
                                                 token="k", failure_out=failures)
        self.assertEqual(1, len(items))
        self.assertEqual(1, len(failures))
        self.assertIn("from:h1", failures[0])
        self.assertIn("429", failures[0])

    def test_fatal_auth_stops_lane(self):
        failures: list[str] = []
        with patch("lib.twitterapi_io.http.get",
                   side_effect=http_mod.HTTPError("Unauthorized", status_code=401)) as m:
            items = twitterapi_io.search_handles(["h1", "h2"], "t", "2026-05-19", "2026-06-18",
                                                 token="k", failure_out=failures)
        self.assertEqual([], items)
        self.assertEqual(1, m.call_count)
        self.assertEqual(["twitterapi.io auth failed (401)"], failures)

    def test_lane_deadline_reported(self):
        failures: list[str] = []
        with patch("lib.twitterapi_io.http.get") as m:
            twitterapi_io.search_mentions(["h1"], "2026-05-19", "2026-06-18", token="k",
                                          failure_out=failures, deadline=time.monotonic() - 1)
        m.assert_not_called()
        self.assertEqual(["twitterapi.io research cancelled or timed out"], failures)

    def test_mentions_lane_drops_own_tweets(self):
        resp = _page([_tweet(1, handle="subject"), _tweet(2, handle="other")])
        with patch("lib.twitterapi_io.http.get", return_value=resp) as m:
            items = twitterapi_io.search_mentions(["subject"], "2026-05-19", "2026-06-18", topic="t", token="k")
        query = _query_of(m.call_args)["query"][0]
        self.assertTrue(query.startswith("@subject -from:subject since:2026-05-19"))
        self.assertEqual(["other"], [it["author_handle"] for it in items])
        self.assertTrue(items[0]["id"].startswith("TM"))

    def test_pipeline_auth_marker_matches(self):
        # pipeline._record_handle_lane_failures recognises auth-shaped lane
        # failures by these two phrases.
        self.assertIn("auth failed", "twitterapi.io auth failed (401)")
        with patch("lib.twitterapi_io.http.get",
                   side_effect=http_mod.HTTPError("pay", status_code=402)):
            failures: list[str] = []
            twitterapi_io.search_handles(["h1"], "t", "2026-05-19", "2026-06-18", token="k", failure_out=failures)
        self.assertIn("key unpaid", failures[0])


class TestProbeWorks(unittest.TestCase):
    def setUp(self):
        twitterapi_io._probe_cache = ("unset", "")

    def tearDown(self):
        twitterapi_io._probe_cache = ("unset", "")

    def test_funded_key(self):
        with patch("lib.twitterapi_io.http.get", return_value=_page([_tweet(1)])) as m:
            self.assertIs(True, twitterapi_io.probe_works("k"))
        self.assertEqual("ok", twitterapi_io.probe_reason())
        self.assertEqual(0, m.call_args.kwargs["retries"])
        self.assertTrue(_query_of(m.call_args)["query"][0].startswith("from:x since:"))

    def test_402_false_with_reason(self):
        with patch("lib.twitterapi_io.http.get", side_effect=http_mod.HTTPError("pay", status_code=402)):
            self.assertIs(False, twitterapi_io.probe_works("k"))
        self.assertIn("unpaid", twitterapi_io.probe_reason())

    def test_401_false(self):
        with patch("lib.twitterapi_io.http.get", side_effect=http_mod.HTTPError("no", status_code=401)):
            self.assertIs(False, twitterapi_io.probe_works("k"))
        self.assertIn("auth failed", twitterapi_io.probe_reason())

    def test_inconclusive_fails_open(self):
        with patch("lib.twitterapi_io.http.get", side_effect=http_mod.HTTPError("boom", status_code=503)):
            self.assertIsNone(twitterapi_io.probe_works("k"))
        twitterapi_io._probe_cache = ("unset", "")
        with patch("lib.twitterapi_io.http.get", side_effect=TimeoutError()):
            self.assertIsNone(twitterapi_io.probe_works("k"))

    def test_no_token(self):
        self.assertIs(False, twitterapi_io.probe_works(""))

    def test_cached(self):
        with patch("lib.twitterapi_io.http.get", return_value=_page([])) as m:
            twitterapi_io.probe_works("k")
            twitterapi_io.probe_works("k")
        self.assertEqual(1, m.call_count)


class TestEnvWiring(unittest.TestCase):
    def setUp(self):
        twitterapi_io._probe_cache = ("unset", "")

    def tearDown(self):
        twitterapi_io._probe_cache = ("unset", "")

    def test_chain_tail_after_xquik(self):
        from lib import env
        self.assertEqual("twitterapi", env.X_BACKEND_ORDER[-1])
        self.assertEqual(
            ["xquik", "twitterapi"],
            env.x_backend_chain({"XQUIK_API_KEY": "a", "TWITTERAPI_IO_API_KEY": "b"}, local_only=True),
        )
        self.assertEqual(["twitterapi"], env.x_backend_chain({"TWITTERAPI_IO_API_KEY": "b"}, local_only=True))
        self.assertEqual([], env.x_backend_chain({}, local_only=True))

    def test_pin(self):
        from lib import env
        cfg = {"TWITTERAPI_IO_API_KEY": "b", "XQUIK_API_KEY": "a", "LAST30DAYS_X_BACKEND": "twitterapi"}
        self.assertEqual(["twitterapi"], env.x_backend_chain(cfg, local_only=True))
        self.assertEqual([], env.x_backend_chain({"LAST30DAYS_X_BACKEND": "twitterapi"}, local_only=True))

    def test_not_in_official_chain(self):
        from lib import env
        cfg = {"LAST30DAYS_HOST": "grok-bot", "TWITTERAPI_IO_API_KEY": "b"}
        self.assertEqual([], env.x_backend_chain(cfg, local_only=True))

    def test_source_with_method(self):
        from lib import env
        self.assertEqual(("twitterapi", "api_key"), env.get_x_source_with_method({"TWITTERAPI_IO_API_KEY": "b"}))

    @patch("lib.xurl_x.is_available", return_value=False)
    @patch("lib.bird_x.get_bird_status")
    def test_status_probe(self, mock_bird, _xurl):
        from lib import env
        mock_bird.return_value = {"installed": False, "authenticated": False, "username": "", "can_install": False}
        with patch("lib.twitterapi_io.http.get", return_value=_page([])):
            status = env.get_x_source_status({"TWITTERAPI_IO_API_KEY": "k"}, probe=True)
        self.assertEqual("twitterapi", status["source"])
        self.assertIs(True, status["twitterapi_working"])
        twitterapi_io._probe_cache = ("unset", "")
        with patch("lib.twitterapi_io.http.get", side_effect=http_mod.HTTPError("pay", status_code=402)):
            status = env.get_x_source_status({"TWITTERAPI_IO_API_KEY": "k"}, probe=True)
        self.assertIsNone(status["source"])
        self.assertIn("unpaid", status["twitterapi_status"])

    def test_fetch_x_backend_dispatch(self):
        from lib import pipeline
        with patch("lib.twitterapi_io.http.get", return_value=_page([_tweet(1)])):
            items, err = pipeline._fetch_x_backend(
                "twitterapi", "rust", "2026-05-19", "2026-06-18", "quick",
                {"TWITTERAPI_IO_API_KEY": "k"},
            )
        self.assertEqual("", err)
        self.assertEqual(1, len(items))

    def test_search_alias(self):
        from lib import pipeline
        self.assertEqual("x", pipeline.SEARCH_ALIAS["twitterapi"])

    def test_descriptor_and_preflight(self):
        from lib import backends, permission_preflight
        spec = next(s for s in backends.get_descriptor("x").backends if s.name == "twitterapi")
        self.assertTrue(spec.paid)
        self.assertFalse(spec.opt_in)
        self.assertIn("TWITTERAPI_IO_API_KEY", spec.requires)
        res = backends.resolve("x", {"TWITTERAPI_IO_API_KEY": "k"})
        self.assertEqual("twitterapi", res.active_backend)
        self.assertIn("twitterapi", permission_preflight.PROVIDER_CREDENTIALS)


if __name__ == "__main__":
    unittest.main()


class TestDoctorAuthNote(unittest.TestCase):
    def test_auth_note_names_only_configured_key(self):
        from lib import doctor
        with patch("lib.doctor.env.x_pending_browser_auth", return_value=False):
            note = doctor._x_auth_path({"TWITTERAPI_IO_API_KEY": "k"})["note"]
        self.assertIn("TWITTERAPI_IO_API_KEY", note)
        self.assertNotIn("XAI_API_KEY", note)
