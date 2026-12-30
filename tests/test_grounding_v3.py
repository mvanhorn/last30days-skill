import io
import json
import threading
import unittest
import urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from lib import grounding, parallel_mcp


class ProviderPublicationDateTests(unittest.TestCase):
    def test_brave_web_and_news_use_the_same_utc_cutoff(self):
        day = "2024-01-16"
        response = {}
        for section in ("web", "news"):
            response[section] = {"results": [
                {"title": section + " in window", "url": f"https://example.com/{section}/in",
                 "page_age": "2024-01-15T23:30:00-02:00"},
                {"title": section + " too late", "url": f"https://example.com/{section}/late",
                 "page_age": "2024-01-16T23:30:00-02:00"},
            ]}
        with patch("lib.grounding.http.request", return_value=response) as request:
            items, _ = grounding.brave_search("example", (day, day), "fixture", include_news=True)
        request.assert_called_once()
        self.assertCountEqual([(row["title"], row["date"]) for row in items],
                              [("web in window", day), ("news in window", day)])

    def test_numeric_id_does_not_supply_a_publication_date(self):
        rows = [
            {"url": "https://example.com/id", "publishedDate": "1705276800123456789"},
            {"url": "https://example.com/epoch", "publishedDate": "1705276800"},
        ]
        with patch("lib.grounding.http.request", return_value={"results": rows}):
            items, _ = grounding.exa_search("topic", ("2024-01-16", "2024-01-16"), "fixture")
        self.assertEqual([(row["url"], row["date"]) for row in items],
                         [("https://example.com/id", None)])

    def test_publication_timestamps_are_filtered_on_their_utc_day(self):
        day = "2024-01-15"
        timestamps = {
            "early": "2024-01-14T23:55:00-02:00",
            "late": "2024-01-16T00:10:00+02:00",
            "before": "2024-01-15T00:10:00+02:00",
            "after": "2024-01-15T23:55:00-02:00",
            "date_only": day,
            "date_prefix": day + " (publication day)",
        }
        for search, field in ((grounding.brave_search, "page_age"), (grounding.exa_search, "publishedDate"),
                              (grounding.parallel_search, "publish_date")):
            with self.subTest(provider=search.__name__):
                rows = [{"title": name, "url": "https://example.com/" + name, field: stamp}
                        for name, stamp in timestamps.items()]
                response = {"results": rows}
                if search is grounding.brave_search:
                    response = {"web": response}
                with patch("lib.grounding.http.request", return_value=response):
                    items, _ = search("topic", (day, day), "fixture", count=len(rows))
                self.assertEqual([(row["title"], row["date"]) for row in items],
                                 [(label, day) for label in ("early", "late", "date_only", "date_prefix")])


class BraveSearchTests(unittest.TestCase):
    def test_brave_search_applies_freshness_and_filters_to_in_range_dated_items(self):
        mock_response = {
            "web": {
                "results": [
                    {
                        "title": "Test Article",
                        "url": "https://example.com/article",
                        "description": "A test snippet",
                        "page_age": "2026-03-10T00:00:00",
                    },
                    {
                        "title": "Old Article",
                        "url": "https://example.com/old",
                        "description": "Should be filtered",
                        "page_age": "2025-12-10T00:00:00",
                    },
                    {
                        "title": "Undated Article",
                        "url": "https://example.com/undated",
                        "description": "Kept because date is unknown",
                    }
                ]
            }
        }
        with patch("lib.grounding.http.request", return_value=mock_response) as mock_req:
            items, artifact = grounding.brave_search("test", ("2026-02-25", "2026-03-27"), "fake-key")
            self.assertEqual(2, len(items))
            self.assertEqual("Test Article", items[0]["title"])
            self.assertEqual("https://example.com/article", items[0]["url"])
            self.assertEqual("2026-03-10", items[0]["date"])
            self.assertEqual("Undated Article", items[1]["title"])
            self.assertIsNone(items[1]["date"])
            self.assertEqual("brave", artifact["label"])
            call_url = mock_req.call_args.args[1]
            self.assertIn("freshness=2026-02-25to2026-03-27", call_url)


class SerperSearchTests(unittest.TestCase):
    def test_serper_search_filters_to_in_range_dated_items(self):
        mock_response = {
            "organic": [
                {
                    "title": "Serper Result",
                    "link": "https://example.com/serper",
                    "snippet": "A serper snippet",
                    "date": "Mar 15, 2026",
                },
                {
                    "title": "Old Result",
                    "link": "https://example.com/old",
                    "snippet": "Should be filtered",
                    "date": "Jan 15, 2026",
                },
                {
                    "title": "Undated Result",
                    "link": "https://example.com/undated",
                    "snippet": "Kept because date is unknown",
                }
            ]
        }
        with patch("lib.grounding.http.request", return_value=mock_response):
            items, artifact = grounding.serper_search("test", ("2026-02-25", "2026-03-27"), "fake-key")
            self.assertEqual(2, len(items))
            self.assertEqual("Serper Result", items[0]["title"])
            self.assertEqual("2026-03-15", items[0]["date"])
            self.assertEqual("Undated Result", items[1]["title"])
            self.assertIsNone(items[1]["date"])
            self.assertEqual("serper", artifact["label"])

    def test_serper_search_keeps_relative_dates(self):
        """Google renders recent results with a relative date, not an absolute one.

        Before these were parsed, every fresh result failed the in-range check
        and the web lane came back empty on short windows.
        """
        mock_response = {
            "organic": [
                {
                    "title": "Two Hours Old",
                    "link": "https://example.com/hours",
                    "snippet": "Fresh enough that Google shows an hour count",
                    "date": "2 hours ago",
                },
                {
                    "title": "One Day Old",
                    "link": "https://example.com/day",
                    "snippet": "Yesterday, relative to the window end",
                    "date": "1 day ago",
                },
                {
                    "title": "Too Old",
                    "link": "https://example.com/stale",
                    "snippet": "Resolves before the window start",
                    "date": "3 weeks ago",
                },
            ]
        }
        with patch("lib.grounding.http.request", return_value=mock_response), \
             patch("lib.grounding._now", return_value=datetime(2026, 3, 27, 12, 0)):
            items, _ = grounding.serper_search("test", ("2026-03-26", "2026-03-27"), "fake-key")
            self.assertEqual(2, len(items))
            self.assertEqual("Two Hours Old", items[0]["title"])
            self.assertEqual("2026-03-27", items[0]["date"])
            self.assertEqual("One Day Old", items[1]["title"])
            self.assertEqual("2026-03-26", items[1]["date"])


    def test_serper_search_keeps_valid_result_after_overlong_relative_age(self):
        response = {
            "organic": [
                {"title": "Malformed", "link": "https://example.com/bad",
                 "date": "9" * 5000 + " days ago"},
                {"title": "Valid", "link": "https://example.com/good",
                 "date": "1 day ago"},
            ]
        }
        with patch("lib.grounding.http.request", return_value=response), \
             patch("lib.grounding._now", return_value=datetime(2026, 3, 27, 12, 0)):
            items, artifact = grounding.serper_search(
                "test", ("2026-03-26", "2026-03-27"), "fake-key"
            )
        self.assertEqual(["https://example.com/good"], [item["url"] for item in items])
        self.assertEqual("2026-03-26", items[0]["date"])
        self.assertEqual(1, artifact["resultCount"])


class WebNewsTests(unittest.TestCase):
    def test_research_stream_keeps_dated_news_and_web_results_in_one_request(self):
        from lib import pipeline, schema

        query = schema.SubQuery(label="primary", search_query="metro opening", ranking_query="metro opening",
                                sources=["grounding"], weight=1.0)
        runtime = schema.ProviderRuntime(reasoning_provider="local", planner_model="local", rerank_model="local")
        root = "https://example.com/"
        now = datetime(2026, 3, 27, 0, 30, tzinfo=timezone.utc)
        for backend in ("brave", "serper"):
            brave = backend == "brave"
            url = "url" if brave else "link"
            date = "page_age" if brave else "date"
            snippet = "description" if brave else "snippet"
            web = [
                {"title": "Transit agency", url: root + "agency"},
                {"title": "Earlier copy of the opening", url: root + "opening?utm_source=web", snippet: "Route details"},
                {"title": "Timetable", url: root + "hours"},
                {"title": "Network map", url: root + "map"},
            ]
            news = [
                {"title": "Old story", url: root + "old", date: "2025-03-25"},
                {"title": "Missing date", url: root + "unknown"},
                {"title": "Metro opening", url: root + "opening", date: "2026-03-25"},
                {"title": "Same story", url: root + "opening#share", date: "2026-03-25"},
                {"title": "Ridership at launch", url: root + "ridership",
                 "age" if brave else "date": "2 hours ago"},
                {"title": "Outside the window", url: root + "after", date: "2026-03-27"},
            ]
            response = {"web": {"results": web}, "news": {"results": news}} if brave else {
                "organic": web, "topStories": news,
            }
            config = {f"{backend.upper()}_API_KEY": "fake-key", "EXCLUDE_SOURCES": "reddit"}
            for mode in ("strict_recent", "balanced_recent", "evergreen_ok"):
                with self.subTest(backend=backend, mode=mode), \
                     patch.object(grounding.http, "request", return_value=response) as request, \
                     patch.object(grounding, "_now", return_value=now):
                    items, artifact = pipeline._retrieve_stream_impl(
                        topic=query.search_query, subquery=query, source="grounding", config=config, depth="quick",
                        date_range=("2026-03-25", "2026-03-26"), runtime=runtime, mock=False, freshness_mode=mode,
                    )
                    request.assert_called_once()
                    self.assertEqual(artifact["resultCount"], len(items))
                    if mode == "strict_recent":
                        self.assertEqual([i["url"] for i in items], [root + suffix for suffix in
                                         ("opening", "agency", "ridership", "hours", "map")])
                        self.assertEqual((items[0]["date"], items[0]["snippet"]), ("2026-03-25", "Route details"))
                        self.assertEqual(items[2]["date"], "2026-03-26")
                        self.assertEqual(items[2]["metadata"]["web_result_type"], "news")
                        self.assertEqual(len({i["id"] for i in items}), len(items))
                    else:
                        self.assertEqual([i["url"] for i in items], [entry[url] for entry in web])

    def test_incomplete_news_sections_leave_valid_web_results_available(self):
        web = {"title": "Transit agency", "url": "https://example.com/agency"}
        for block in (None, "pending", {"results": [None, {"url": 7, "page_age": 12}]}):
            with self.subTest(block=block), patch.object(grounding.http, "request", return_value={
                "web": {"results": [web]}, "news": block,
            }):
                items, artifact = grounding.brave_search(
                    "transit", ("2026-03-01", "2026-03-31"), "fake-key", include_news=True,
                )
                self.assertEqual([item["url"] for item in items], [web["url"]])
                self.assertEqual(artifact["resultCount"], 1)

    def test_news_only_reply_fills_the_requested_limit_and_obeys_historical_cutoff(self):
        now = datetime(2026, 3, 28, tzinfo=timezone.utc)
        news = [{"title": f"Article {i}", "link": f"https://example.com/{i}", "date": f"{i} days ago"}
                for i in range(1, 7)]
        with patch.object(grounding.http, "request", return_value={"topStories": news}), \
             patch.object(grounding, "_now", return_value=now):
            items, artifact = grounding.serper_search(
                "transit", ("2026-03-21", "2026-03-25"), "fake-key", count=2, include_news=True,
            )
        self.assertEqual([item["date"] for item in items], ["2026-03-25", "2026-03-24"])
        self.assertEqual(artifact["resultCount"], 2)

    def test_story_budget_reaches_headlines_that_name_the_subject(self):
        from lib import pipeline, render, schema

        topic = "Alex Rivera"
        article = "https://press.example/alex-rivera"
        news = [{"title": title, "link": f"https://press.example/{index}", "date": "2026-03-25"}
                for index, title in enumerate(("Rivera opens exhibition", "Arts fair", "Rivera visits museum"))]
        news.append({"title": "Alex Rivera exhibits new work", "link": article, "date": "2026-03-25"})
        web = [{"title": f"{topic} gallery", "link": "https://museum.example/gallery"},
               {"title": f"{topic} profile", "link": "https://museum.example/profile"}]
        plan = {"intent": "breaking_news", "freshness_mode": "strict_recent", "cluster_mode": "story",
                "subqueries": [{"label": "primary", "search_query": topic, "ranking_query": topic,
                                "sources": ["grounding"]}]}
        with patch.object(grounding.http, "request", return_value={"topStories": news, "organic": web}) as request:
            report = pipeline.run(
                topic=topic, depth="quick", requested_sources=["grounding"], external_plan=plan,
                config={"SERPER_API_KEY": "fake-key", "EXCLUDE_SOURCES": "reddit"},
                web_backend="serper", as_of_date="2026-03-26",
            )
        request.assert_called_once()
        self.assertIn(article, {r["url"] for r in schema.to_agent_export(report)["results"]})
        self.assertIn(article, render.render_compact(report))


class SerperRelativeDateTests(unittest.TestCase):
    NOON = datetime(2026, 3, 27, 12, 0)

    def test_absolute_formats_are_unchanged(self):
        for raw, expected in (
            ("Mar 15, 2026", "2026-03-15"),
            ("March 15, 2026", "2026-03-15"),
            ("2026-03-15", "2026-03-15"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, grounding._parse_serper_date(raw, self.NOON))

    def test_relative_units_resolve_against_query_time(self):
        for raw, expected in (
            ("45 minutes ago", "2026-03-27"),
            ("2 hours ago", "2026-03-27"),
            ("1 day ago", "2026-03-26"),
            ("5 days ago", "2026-03-22"),
            ("2 weeks ago", "2026-03-13"),
            ("3 months ago", "2025-12-27"),
            ("about 2 days ago", "2026-03-25"),
            ("today", "2026-03-27"),
            ("yesterday", "2026-03-26"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, grounding._parse_serper_date(raw, self.NOON))

    def test_historical_window_dates_against_query_time(self):
        """A relative label describes age at query time, not age at the window end.

        Searching a past window with --as-of still runs today, so Serper labels a
        result from the window with its age as of today. Anchoring to the window
        end would place it before the window and discard it.
        """
        self.assertEqual(
            "2026-03-15",
            grounding._parse_serper_date("12 days ago", now=datetime(2026, 3, 27, 12, 0)),
        )

    def test_unparseable_and_missing_dates_still_return_none(self):
        for raw in ("", "sometime last spring", "ago 2 days", "many hours ago"):
            with self.subTest(raw=raw):
                self.assertIsNone(grounding._parse_serper_date(raw, self.NOON))

    def test_defaults_to_the_current_clock(self):
        with patch("lib.grounding._now", return_value=datetime(2026, 3, 27, 12, 0)):
            self.assertEqual("2026-03-26", grounding._parse_serper_date("1 day ago"))

    def test_sub_day_labels_cross_the_midnight_boundary(self):
        """A sub-day age is exact, so it must not be rounded up to the query date.

        Just after midnight, "23 hours ago" names yesterday. Stamping it with
        today's date both misreports the publication date downstream and lets a
        one-day window admit a result that falls outside it.
        """
        just_after_midnight = datetime(2026, 3, 27, 0, 30)
        for raw, expected in (
            ("23 hours ago", "2026-03-26"),
            ("20 minutes ago", "2026-03-27"),
            ("2 hours ago", "2026-03-26"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(
                    expected, grounding._parse_serper_date(raw, just_after_midnight)
                )

    def test_absurd_ages_are_unparseable_rather_than_fatal(self):
        """One malformed label must not take the whole web lane down with it.

        The amount is unbounded, and a large enough one overflows `timedelta` or
        runs off the end of `date`. That has to read as an unparseable date, the
        same as any other junk value, not as an exception escaping the result
        loop in `serper_search`.
        """
        for raw in ("999999999 years ago", "3000000 days ago", "99999999999 hours ago"):
            with self.subTest(raw=raw):
                self.assertIsNone(grounding._parse_serper_date(raw, self.NOON))

    def test_long_zero_padded_age_is_still_parseable(self):
        self.assertEqual(
            "2026-03-26",
            grounding._parse_serper_date("0" * 5000 + "1 day ago", self.NOON),
        )


class ExaSearchTests(unittest.TestCase):
    def test_exa_search_filters_to_in_range_dated_items(self):
        mock_response = {
            "results": [
                {
                    "title": "Exa Result",
                    "url": "https://example.com/exa",
                    "text": "An exa snippet about AI trends",
                    "publishedDate": "2026-03-15T00:00:00.000Z",
                    "score": 0.85,
                },
                {
                    "title": "Old Exa Result",
                    "url": "https://example.com/old-exa",
                    "text": "Should be filtered out",
                    "publishedDate": "2025-12-01T00:00:00.000Z",
                    "score": 0.7,
                },
                {
                    "title": "Undated Exa Result",
                    "url": "https://example.com/undated-exa",
                    "text": "Kept because date is unknown",
                },
            ]
        }
        with patch("lib.grounding.http.request", return_value=mock_response) as mock_req:
            items, artifact = grounding.exa_search("test", ("2026-02-25", "2026-03-27"), "fake-exa-key")
            self.assertEqual(2, len(items))
            self.assertEqual("Exa Result", items[0]["title"])
            self.assertEqual("https://example.com/exa", items[0]["url"])
            self.assertEqual("2026-03-15", items[0]["date"])
            self.assertEqual("Undated Exa Result", items[1]["title"])
            self.assertIsNone(items[1]["date"])
            self.assertTrue(items[0]["id"].startswith("WE"))
            self.assertEqual("exa", artifact["label"])
            self.assertEqual(2, artifact["resultCount"])
            # Verify API call
            call_args = mock_req.call_args
            self.assertEqual("POST", call_args.args[0])
            self.assertEqual("https://api.exa.ai/search", call_args.args[1])
            self.assertEqual("fake-exa-key", call_args.kwargs["headers"]["x-api-key"])
            body = call_args.kwargs["json_data"]
            self.assertEqual({"highlights": True}, body["contents"])
            self.assertEqual("auto", body["type"])
            self.assertIn("startPublishedDate", body)
            self.assertIn("endPublishedDate", body)

    def test_exa_search_prefers_highlights_and_falls_back_to_text(self):
        mock_response = {
            "results": [
                {
                    "title": "Highlighted",
                    "url": "https://example.com/highlights",
                    "highlights": ["First relevant passage.", "Second passage."],
                    "text": "Unused full text",
                    "publishedDate": "2026-03-15T00:00:00.000Z",
                },
                {
                    "title": "String highlight",
                    "url": "https://example.com/string",
                    "highlights": "A single highlight string",
                    "text": "Unused",
                },
                {
                    "title": "Empty highlights",
                    "url": "https://example.com/empty",
                    "highlights": ["", None, 1],
                    "text": "Text after empty highlights",
                },
                {
                    "title": "Text only",
                    "url": "https://example.com/text",
                    "text": "Legacy text extract",
                    "publishedDate": "2026-03-16T00:00:00.000Z",
                },
                "not a dict",
                {"title": "No URL", "text": "dropped"},
            ]
        }
        with patch("lib.grounding.http.request", return_value=mock_response):
            items, _artifact = grounding.exa_search(
                "test", ("2026-02-25", "2026-03-27"), "fake-exa-key",
            )
        snippets = [item["snippet"] for item in items]
        self.assertEqual(
            [
                "First relevant passage. Second passage.",
                "A single highlight string",
                "Text after empty highlights",
                "Legacy text extract",
            ],
            snippets,
        )

    def test_exa_company_search_omits_publication_dates(self):
        with patch("lib.grounding.http.request", return_value={"results": []}) as mock_req:
            grounding.exa_company_search(
                "companies developing payments APIs", "key",
                objective="Find competing companies",
            )
        body = mock_req.call_args.kwargs["json_data"]
        self.assertEqual("company", body["category"])
        self.assertEqual("Find competing companies", body["objective"])
        self.assertNotIn("startPublishedDate", body)
        self.assertNotIn("endPublishedDate", body)
        self.assertNotIn("excludeDomains", body)
        self.assertEqual({"highlights": True}, body["contents"])

    def test_exa_people_search_omits_dates_and_exclude_domains(self):
        with patch("lib.grounding.http.request", return_value={"results": []}) as mock_req:
            grounding.exa_people_search("Patrick Collison Stripe", "key")
        body = mock_req.call_args.kwargs["json_data"]
        self.assertEqual("people", body["category"])
        self.assertNotIn("startPublishedDate", body)
        self.assertNotIn("endPublishedDate", body)
        self.assertNotIn("excludeDomains", body)

    def test_exa_search_drops_dates_even_if_a_range_is_passed_for_company(self):
        """category=company must not send dates: Exa returns HTTP 400."""
        with patch("lib.grounding.http.request", return_value={"results": []}) as mock_req:
            grounding.exa_search(
                "Stripe", ("2026-02-25", "2026-03-27"), "key", category="company",
            )
        body = mock_req.call_args.kwargs["json_data"]
        self.assertNotIn("startPublishedDate", body)
        self.assertNotIn("endPublishedDate", body)

    def test_exa_search_returns_empty_for_no_results(self):
        with patch("lib.grounding.http.request", return_value={"results": []}):
            items, artifact = grounding.exa_search("test", ("2026-02-25", "2026-03-27"), "key")
            self.assertEqual([], items)
            self.assertEqual(0, artifact["resultCount"])


class ParallelSearchTests(unittest.TestCase):
    def test_parallel_search_filters_to_in_range_dated_items(self):
        today = datetime.now(timezone.utc).date()
        date_range = ((today - timedelta(days=30)).isoformat(), today.isoformat())
        mock_response = {
            "results": [
                {
                    "title": "Parallel Result",
                    "url": "https://example.com/parallel",
                    "snippet": "A parallel snippet",
                    "publish_date": f"{today.isoformat()}T00:00:00Z",
                },
                {
                    "title": "Old Parallel Result",
                    "url": "https://example.com/old-parallel",
                    "snippet": "Should be filtered",
                    "publish_date": "2025-12-01T00:00:00Z",
                },
                {
                    "title": "Undated Parallel Result",
                    "url": "https://example.com/undated-parallel",
                    "snippet": "Kept because date is unknown",
                },
            ]
        }
        with patch("lib.grounding.http.request", return_value=mock_response) as mock_req:
            items, artifact = grounding.parallel_search(
                "test", date_range, "fake-parallel-key"
            )
            self.assertEqual(2, len(items))
            self.assertEqual("Parallel Result", items[0]["title"])
            self.assertEqual("https://example.com/parallel", items[0]["url"])
            self.assertEqual(today.isoformat(), items[0]["date"])
            self.assertEqual("Undated Parallel Result", items[1]["title"])
            self.assertIsNone(items[1]["date"])
            self.assertTrue(items[0]["id"].startswith("WP"))
            self.assertEqual("parallel", artifact["label"])
            self.assertEqual(2, artifact["resultCount"])
            self.assertEqual("POST", mock_req.call_args.args[0])
            self.assertEqual("https://api.parallel.ai/v1/search", mock_req.call_args.args[1])
            self.assertEqual("fake-parallel-key", mock_req.call_args.kwargs["headers"]["x-api-key"])

    def test_parallel_search_returns_empty_for_no_results(self):
        with patch("lib.grounding.http.request", return_value={"results": []}):
            items, artifact = grounding.parallel_search("test", ("2026-02-25", "2026-03-27"), "key")
            self.assertEqual([], items)
            self.assertEqual(0, artifact["resultCount"])


class WebSearchDispatchTests(unittest.TestCase):
    def test_auto_selects_brave_when_key_present(self):
        config = {"BRAVE_API_KEY": "test-key"}
        with patch("lib.grounding.brave_search", return_value=([], {})) as mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock.assert_called_once()

    def test_auto_selects_exa_when_only_exa_key(self):
        config = {"EXA_API_KEY": "test-key"}
        with patch("lib.grounding.exa_search", return_value=([], {})) as mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock.assert_called_once()

    def test_auto_selects_serper_when_only_serper_key(self):
        config = {"SERPER_API_KEY": "test-key"}
        with patch("lib.grounding.serper_search", return_value=([], {})) as mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock.assert_called_once()

    def test_auto_selects_parallel_when_only_parallel_key(self):
        config = {"PARALLEL_API_KEY": "test-key"}
        with patch("lib.grounding.parallel_search", return_value=([], {})) as mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock.assert_called_once()

    def test_auto_returns_empty_when_no_keys_and_native_search(self):
        # On a native-search host (signal set) with no paid key, the engine
        # leaves general web to the model's own search and returns nothing.
        config = {"LAST30DAYS_NATIVE_SEARCH": "1"}
        items, artifact = grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
        self.assertEqual([], items)
        self.assertEqual({}, artifact)

    def test_auto_falls_to_keyless_when_no_keys_and_no_native_search(self):
        # No paid key and no native search -> keyless floor is used.
        with patch("lib.grounding.web_search_keyless.keyless_search",
                   return_value=([], {"label": "keyless"})) as mock_keyless:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="auto")
        mock_keyless.assert_called_once()

    def test_explicit_keyless_backend_invokes_keyless(self):
        with patch("lib.grounding.web_search_keyless.keyless_search",
                   return_value=([], {"label": "keyless"})) as mock_keyless:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="keyless")
        mock_keyless.assert_called_once()

    def test_none_returns_empty(self):
        config = {"BRAVE_API_KEY": "test-key"}
        items, artifact = grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="none")
        self.assertEqual([], items)

    def test_auto_prefers_brave_over_exa(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key"}
        with patch("lib.grounding.brave_search", return_value=([], {})) as mock_brave, \
             patch("lib.grounding.exa_search", return_value=([], {})) as mock_exa:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock_brave.assert_called_once()
            mock_exa.assert_not_called()

    def test_auto_prefers_exa_over_serper(self):
        config = {"EXA_API_KEY": "exa-key", "SERPER_API_KEY": "serper-key"}
        with patch("lib.grounding.exa_search", return_value=([], {})) as mock_exa, \
             patch("lib.grounding.serper_search", return_value=([], {})) as mock_serper:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock_exa.assert_called_once()
            mock_serper.assert_not_called()

    def test_auto_prefers_serper_over_parallel(self):
        config = {"SERPER_API_KEY": "serper-key", "PARALLEL_API_KEY": "parallel-key"}
        with patch("lib.grounding.serper_search", return_value=([], {})) as mock_serper, \
             patch("lib.grounding.parallel_search", return_value=([], {})) as mock_parallel:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock_serper.assert_called_once()
            mock_parallel.assert_not_called()

    def test_auto_prefers_brave_when_all_keys_present(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key", "SERPER_API_KEY": "serper-key"}
        with patch("lib.grounding.brave_search", return_value=([], {})) as mock_brave, \
             patch("lib.grounding.exa_search", return_value=([], {})) as mock_exa, \
             patch("lib.grounding.serper_search", return_value=([], {})) as mock_serper:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            mock_brave.assert_called_once()
            mock_exa.assert_not_called()
            mock_serper.assert_not_called()

    def test_explicit_exa_without_key_raises(self):
        with self.assertRaises(RuntimeError):
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="exa")

    def test_explicit_brave_without_key_raises(self):
        with self.assertRaises(RuntimeError):
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="brave")

    def test_explicit_parallel_without_key_raises(self):
        with self.assertRaises(RuntimeError):
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="parallel")

    def test_unsupported_backend_raises(self):
        with self.assertRaises(ValueError):
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), {}, backend="google")


class RedditEnrichmentGateTests(unittest.TestCase):
    """EXCLUDE_SOURCES=reddit must suppress the web-search Reddit enrichment.

    Otherwise a user who explicitly excluded Reddit would still get Reddit
    content smuggled back in via web-search URLs that happen to point at
    reddit.com threads.
    """

    def test_reddit_excluded_via_exclude_sources_skips_enrichment(self):
        config = {"BRAVE_API_KEY": "k", "EXCLUDE_SOURCES": "reddit"}
        items = [{"url": "https://www.reddit.com/r/python/comments/abc/title/", "snippet": "original"}]
        with patch("lib.grounding.brave_search", return_value=(items, {})), \
             patch("lib.grounding._enrich_reddit_items") as enrich_mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            enrich_mock.assert_not_called()

    def test_reddit_excluded_case_insensitive(self):
        for value in ("REDDIT", "Reddit", " reddit ", "x,reddit,y"):
            config = {"BRAVE_API_KEY": "k", "EXCLUDE_SOURCES": value}
            self.assertTrue(
                grounding._reddit_excluded(config),
                msg=f"_reddit_excluded should be True for EXCLUDE_SOURCES={value!r}",
            )

    def test_reddit_not_excluded_when_other_sources_listed(self):
        config = {"EXCLUDE_SOURCES": "tiktok,instagram"}
        self.assertFalse(grounding._reddit_excluded(config))

    def test_enrichment_runs_when_reddit_not_excluded(self):
        config = {"BRAVE_API_KEY": "k"}
        items = [{"url": "https://www.reddit.com/r/python/comments/abc/title/", "snippet": "original"}]
        with patch("lib.grounding.brave_search", return_value=(items, {})), \
             patch("lib.grounding._enrich_reddit_items", return_value=items) as enrich_mock:
            grounding.web_search("test", ("2026-02-25", "2026-03-27"), config, backend="auto")
            enrich_mock.assert_called_once()


class RedditEnrichItemsTests(unittest.TestCase):
    """Direct tests for `_enrich_reddit_items`: Reddit web results are filled
    through the Reddit hydrator (Arctic Shift), and a result the archive could
    not fill stays as the search gave it.
    """

    def test_throttled_archive_leaves_results_unchanged(self):
        from lib import reddit_arctic

        item1 = {"url": "https://www.reddit.com/r/python/comments/aaa/x/", "snippet": "a"}
        item2 = {"url": "https://www.reddit.com/r/python/comments/bbb/y/", "snippet": "b"}
        with patch.object(reddit_arctic, "fetch_posts_by_ids", return_value=({}, "throttled")) as ids, \
             patch.object(reddit_arctic, "fetch_comment_tree") as tree:
            result = grounding._enrich_reddit_items([item1, item2])
        ids.assert_called_once()
        tree.assert_not_called()
        self.assertEqual(["a", "b"], [r["snippet"] for r in result])
        self.assertFalse(any("enriched_via" in r for r in result))

class RedditEnrichmentIsolationTests(unittest.TestCase):
    def test_enrichment_http_failure_does_not_poison_web_source(self):
        """A reddit.com enrichment fetch failure (e.g. a 403 on a datacenter IP)
        is a secondary operation on already-retrieved web results; it must not be
        attributed to the web/grounding source and discard those results."""
        from lib import http

        retrieved = [
            {"url": "https://www.reddit.com/r/x/comments/1/abc/", "title": "T", "snippet": "s"},
        ]

        def fake_enrich(items):
            # The enricher swallows the error, but the http layer records the
            # terminal failure into whatever capture sink is currently active.
            http._record_failure(http.HTTPError("Blocked", status_code=403))
            return items

        with http.capture_failures() as source_sink:
            with patch.object(grounding, "web_search_keyless") as wsk, \
                 patch.object(grounding, "_enrich_reddit_items", side_effect=fake_enrich):
                wsk.keyless_search.return_value = (list(retrieved), {"keyless_backend": "startpage"})
                items, _ = grounding.web_search(
                    "q", ("2026-02-25", "2026-03-27"), {}, backend="keyless")

        self.assertEqual(len(items), 1)
        # The enrichment 403 is isolated in its own sink; the source's sink is clean.
        self.assertEqual(source_sink, [])


class ParallelMCPRuntimeTests(unittest.TestCase):
    class _Response:
        def __init__(self, payload, session=None, content_type="application/json"):
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode() if payload is not None else b""
            self.body = io.BytesIO(raw)
            self.headers = {"Content-Type": content_type}
            if session:
                self.headers["Mcp-Session-Id"] = session
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self, size=-1):
            return self.body.read(size)
        def readline(self, size=-1):
            return self.body.readline(size)

    def test_explicit_parallel_mcp_discovers_invokes_and_maps_anonymous_result(self):
        responses = iter([
            self._Response({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}}, "session-1"),
            self._Response(None),
            self._Response({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "web_search"}, {"name": "web_fetch"}]}}),
            self._Response({"jsonrpc": "2.0", "id": 3, "result": {"structuredContent": {"results": [{"url": "https://example.com/evidence", "title": None, "publish_date": "2026-08-01", "excerpts": ["Useful evidence"]}]}}}),
            self._Response(None),
        ])
        requests = []
        def open_response(request, timeout):
            requests.append(request)
            return next(responses)
        with patch("lib.parallel_mcp.urllib.request.OpenerDirector.open", side_effect=open_response):
            items, artifact = grounding.web_search(
                "agent runtimes", ("2026-07-27", "2026-08-26"), {}, backend="parallel-mcp"
            )
        self.assertEqual("https://example.com/evidence", items[0]["url"])
        self.assertEqual("Useful evidence", items[0]["snippet"])
        self.assertEqual("2026-08-01", items[0]["date"])
        self.assertEqual("parallel-mcp", artifact["label"])
        self.assertEqual(
            {"https://mcp.parallel.ai/mcp?tools=web_search"},
            {request.full_url for request in requests},
        )
        self.assertTrue(all(request.get_header("Authorization") is None for request in requests))
        self.assertTrue(all(request.get_header("Mcp-session-id") == "session-1" for request in requests[1:]))
        self.assertTrue(all(request.get_header("Mcp-protocol-version") == "2025-03-26" for request in requests[1:]))
        self.assertEqual("DELETE", requests[-1].method)
        messages = [json.loads(request.data) for request in requests if request.data]
        self.assertEqual(["initialize", "notifications/initialized", "tools/list", "tools/call"], [message["method"] for message in messages])
        self.assertEqual("web_search", messages[-1]["params"]["name"])
        self.assertEqual(["agent runtimes"], messages[-1]["params"]["arguments"]["search_queries"])
        self.assertNotIn("max_results", messages[-1]["params"]["arguments"])

    def test_parallel_mcp_rejects_oversized_response(self):
        class OversizedResponse(self._Response):
            def read(self, size=-1):
                self.requested_size = size
                return b"x" * size
        response = OversizedResponse(None)
        with patch("lib.parallel_mcp.urllib.request.OpenerDirector.open", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "exceeded 4 MiB"):
                grounding.web_search(
                    "test", ("2026-07-27", "2026-08-26"), {}, backend="parallel-mcp"
                )
        self.assertEqual(4 * 1024 * 1024 + 1, response.requested_size)

    def test_auto_without_opt_in_does_not_contact_parallel_mcp(self):
        with patch("lib.grounding.parallel_mcp.search") as mcp_search, \
             patch("lib.grounding.web_search_keyless.keyless_search", return_value=([], {})):
            grounding.web_search("test", ("2026-07-27", "2026-08-26"), {}, backend="auto")
        mcp_search.assert_not_called()

    def test_explicit_parallel_mcp_preserves_optional_bearer_auth(self):
        with patch("lib.grounding.parallel_mcp.search", return_value=([], {})) as mcp_search:
            grounding.web_search(
                "test", ("2026-07-27", "2026-08-26"),
                {"PARALLEL_API_KEY": "test-key"}, backend="parallel-mcp",
            )
        mcp_search.assert_called_once_with("test", ("2026-07-27", "2026-08-26"), "test-key")

    @contextmanager
    def _server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_redirects_never_forward_auth_session_or_search_data(self):
        target_requests = []
        original_requests = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                target_requests.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()
            do_POST = do_GET
            def log_message(self, *_args):
                pass

        class Redirect(Target):
            def do_POST(self):
                original_requests.append(dict(self.headers))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(int(self.path.strip("/")))
                self.send_header("Location", target_url)
                self.end_headers()

        with self._server(Target) as target_url, self._server(Redirect) as source_url:
            for status in (301, 302, 303, 307, 308):
                with self.subTest(status=status), patch.object(parallel_mcp, "PARALLEL_MCP_URL", f"{source_url}/{status}"):
                    with self.assertRaises(urllib.error.HTTPError) as raised:
                        parallel_mcp._request(
                            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                            "test-key", "test-session",
                        )
                    self.assertEqual(status, raised.exception.code)
                    raised.exception.close()
        self.assertEqual([], target_requests)
        self.assertEqual(5, len(original_requests))
        self.assertTrue(all(headers["Authorization"] == "Bearer test-key" for headers in original_requests))
        self.assertTrue(all(headers["Mcp-Session-Id"] == "test-session" for headers in original_requests))

    def test_sse_matches_request_and_returns_without_waiting_for_eof(self):
        class OpenStream(self._Response):
            def read(self, size=-1):
                raise AssertionError("SSE must not wait for the whole body")
            def readline(self, size=-1):
                line = super().readline(size)
                if not line:
                    raise AssertionError("SSE must stop at the matching response")
                return line

        response = OpenStream(
            b': heartbeat\r\n\r\n'
            b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\r\n\r\n'
            b'data: {"jsonrpc":"2.0","id":99,"result":{}}\r\n\r\n'
            b'event: message\r\ndata: {"jsonrpc":"2.0",\r\ndata: "id":3,"result":{"content":[]}}\r\n\r\n',
            content_type="text/event-stream; charset=utf-8",
        )
        self.assertEqual({"content": []}, parallel_mcp._read_response(response, 3)["result"])

    def test_sse_supports_batched_messages(self):
        payload = b'data: [{"jsonrpc":"2.0","method":"notifications/progress"},{"jsonrpc":"2.0","id":3,"result":{}}]\n\n'
        response = self._Response(payload, content_type="text/event-stream")
        self.assertEqual(3, parallel_mcp._read_response(response, 3)["id"])

    def test_sse_response_cap_includes_heartbeats_and_all_events(self):
        for payload in (b":" + b"x" * 80, b": heartbeat\n\n" * 10):
            with self.subTest(payload=payload), patch.object(parallel_mcp, "_MAX_RESPONSE_BYTES", 64):
                response = self._Response(payload, content_type="text/event-stream")
                with self.assertRaisesRegex(RuntimeError, "exceeded 4 MiB"):
                    parallel_mcp._read_response(response, 3)

    def test_rejects_missing_or_mismatched_rpc_response(self):
        for payload, content_type in (
            ({"jsonrpc": "2.0", "id": 99, "result": {}}, "application/json"),
            (None, "application/json"),
            (b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n', "text/event-stream"),
        ):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(RuntimeError, "missing the requested"):
                    parallel_mcp._read_response(self._Response(payload, content_type=content_type), 3)

    def test_filters_dates_and_invalid_urls_before_applying_result_limit(self):
        rows = [
            {"url": "https://example.com/old", "publish_date": "2026-07-26"},
            {"url": "https://example.com/future", "publish_date": "2026-08-27"},
            {"url": "https://example.com/early-offset", "publish_date": "2026-07-27T00:10:00+02:00"},
            {"url": "https://example.com/late-offset", "publish_date": "2026-08-26T23:55:00-02:00"},
            {"url": "https://example.com/undated"},
            {"url": "https://example.com/invalid-date", "publish_date": "not-a-date"},
            {"url": "https:///missing-host", "publish_date": "2026-08-01"},
            {"url": "https://[invalid", "publish_date": "2026-08-01"},
            {"url": "https://example.com/start", "publish_date": "2026-07-27T12:00:00Z", "excerpts": "Start evidence"},
            {"url": "https://example.com/end", "publish_date": "2026-08-27T00:10:00+02:00", "excerpts": ["End evidence"]},
            {"url": "https://example.com/extra", "publish_date": "2026-08-01"},
        ]
        responses = [
            ({"result": {"protocolVersion": "2025-03-26"}}, None),
            ({}, None),
            ({"result": {"tools": [{"name": "web_search"}]}}, None),
            ({"result": {"content": [{"type": "text", "text": json.dumps({"results": rows})}]}}, None),
        ]
        with patch.object(parallel_mcp, "_request", side_effect=responses):
            items, artifact = parallel_mcp.search("test", ("2026-07-27", "2026-08-26"), count=2)
        self.assertEqual(["2026-07-27", "2026-08-26"], [item["date"] for item in items])
        self.assertEqual(["Start evidence", "End evidence"], [item["snippet"] for item in items])
        self.assertEqual(2, artifact["resultCount"])

    def test_empty_results_are_distinct_from_malformed_payloads(self):
        self.assertEqual([], parallel_mcp._search_rows({"structuredContent": {"results": []}}))
        for value in (42, "invalid", {"results": 42}):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "no results array"):
                parallel_mcp._search_rows({"structuredContent": value})

    def test_discovers_web_search_on_later_page_and_cleanup_failure_is_nonfatal(self):
        responses = [
            ({"result": {"protocolVersion": "2025-03-26"}}, "session-1"),
            ({}, "session-1"),
            ({"result": {"tools": [{"name": "web_fetch"}], "nextCursor": "page-2"}}, "session-1"),
            ({"result": {"tools": [{"name": "web_search"}]}}, "session-1"),
            ({"result": {"structuredContent": {"results": []}}}, "session-1"),
            urllib.error.HTTPError(parallel_mcp.PARALLEL_MCP_URL, 405, "Not allowed", {}, None),
        ]
        with patch.object(parallel_mcp, "_request", side_effect=responses) as request:
            items, _ = parallel_mcp.search("test", ("2026-07-27", "2026-08-26"))
        self.assertEqual([], items)
        self.assertEqual({"cursor": "page-2"}, request.call_args_list[3].args[0]["params"])
        self.assertEqual(4, request.call_args_list[4].args[0]["id"])
        self.assertEqual((None, None, "session-1"), request.call_args_list[-1].args)

    def test_failed_discovery_still_terminates_session_and_preserves_error(self):
        responses = [
            ({"result": {"protocolVersion": "2025-03-26"}}, "session-1"),
            ({}, "session-1"),
            ({"error": {"message": "Discovery failed"}}, "session-1"),
            OSError("Cleanup failed"),
        ]
        with patch.object(parallel_mcp, "_request", side_effect=responses) as request:
            with self.assertRaisesRegex(RuntimeError, "Discovery failed"):
                parallel_mcp.search("test", ("2026-07-27", "2026-08-26"))
        self.assertIsNone(request.call_args.args[0])

    def test_unsupported_protocol_is_rejected_before_search(self):
        responses = [({"result": {"protocolVersion": "unsupported"}}, "session-1"), ({}, None)]
        with patch.object(parallel_mcp, "_request", side_effect=responses) as request:
            with self.assertRaisesRegex(RuntimeError, "unsupported protocol version"):
                parallel_mcp.search("test", ("2026-07-27", "2026-08-26"))
        self.assertEqual(2, request.call_count)
        self.assertIsNone(request.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
