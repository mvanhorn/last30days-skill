from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lib import http, stocktwits


class StocktwitsPaginationIntegrityTest(unittest.TestCase):
    def message(self, message_id, sentiment):
        return {
            "id": message_id,
            "created_at": "2026-10-02T00:00:00Z",
            "entities": {"sentiment": {"basic": sentiment}},
        }

    def test_search_and_freshness_count_overlapping_messages_once(self):
        pages = [
            {"messages": [self.message(3, "Bullish"), self.message(2, "Bearish")], "cursor": {"more": True, "max": 2}},
            {"messages": [self.message("2", "Bearish"), self.message(1, "Bullish")]},
        ]
        with patch.object(stocktwits, "_get_json", side_effect=pages), patch.object(stocktwits.time, "sleep"):
            search = stocktwits.search_stocktwits("$ACME")
        self.assertEqual([3, 2, 1], [message["id"] for message in search["messages"]])
        self.assertNotIn("error", search)

        item = SimpleNamespace(metadata={"symbol": "ACME"}, url="https://example.com/ACME")
        with patch.object(http, "request", side_effect=pages):
            refreshed = stocktwits.refetch_datum(item, "pct_bullish")
        self.assertEqual(stocktwits.aggregate_sentiment(search["messages"])["pct_bullish"], refreshed["value"])

    def test_overlap_cannot_expand_the_sample_before_date_filtering(self):
        messages = [
            self.message(120 - i, "Bullish" if i < 60 else "Bearish")
            for i in range(120)
        ]
        messages[0]["created_at"] = "2026-10-03T00:00:00Z"
        pages = [
            {"messages": messages[i:i + 30], "cursor": {"more": True, "max": 91 - i}}
            for i in (0, 29, 58)
        ]
        for to_date, expected in ((None, messages[:60]), ("2026-10-02", messages[1:60])):
            with self.subTest(to_date=to_date):
                with patch.object(stocktwits, "_get_json", side_effect=pages), patch.object(stocktwits.time, "sleep"):
                    search = stocktwits.search_stocktwits("$ACME", to_date=to_date)
                self.assertNotIn("error", search)
                self.assertEqual(expected, search["messages"])

                item = SimpleNamespace(
                    metadata={"symbol": "ACME", "freshness_window": search["freshness_window"]},
                    url="https://example.com/ACME",
                )
                with patch.object(http, "request", side_effect=pages):
                    refreshed = stocktwits.refetch_datum(item, "pct_bullish")
                self.assertEqual(100, refreshed["value"])
                self.assertEqual(expected[0]["created_at"], refreshed["timestamp"])

    def test_repeated_cursor_reports_incomplete_sample_without_refetching_again(self):
        pages = [
            {"messages": [self.message(3, "Bullish")], "cursor": {"more": True, "max": 2}},
            {"messages": [self.message(2, "Bearish")], "cursor": {"more": True, "max": "2"}},
        ]
        with patch.object(stocktwits, "_get_json", side_effect=pages) as fetch, patch.object(stocktwits.time, "sleep"):
            search = stocktwits.search_stocktwits("$ACME")
        self.assertEqual(2, fetch.call_count)
        self.assertEqual([3, 2], [message["id"] for message in search["messages"]])
        self.assertIn("repeated cursor", search["error"])

        item = SimpleNamespace(metadata={"symbol": "ACME"}, url="https://example.com/ACME")
        with patch.object(http, "request", side_effect=pages) as refresh:
            with self.assertRaisesRegex(ValueError, "repeated cursor"):
                stocktwits.refetch_datum(item, "pct_bullish")
        self.assertEqual(2, refresh.call_count)

    def test_changing_cursors_cannot_extend_a_duplicate_stream_indefinitely(self):
        batch = [self.message(i, "Bullish") for i in range(30)]
        pages = [
            {"messages": batch, "cursor": {"more": True, "max": 1000 - i}}
            for i in range(20)
        ]
        pages.append({"messages": []})
        item = SimpleNamespace(metadata={"symbol": "ACME"}, url="https://example.com/ACME")
        for last_batch in (batch, []):
            with self.subTest(last_page_size=len(last_batch)):
                pages[4]["messages"] = last_batch
                with (
                    patch.object(stocktwits, "_get_json", side_effect=pages) as fetch,
                    patch.object(stocktwits.time, "sleep"),
                ):
                    search = stocktwits.search_stocktwits("$ACME")
                self.assertEqual(5, fetch.call_count)
                self.assertEqual(batch, search["messages"])
                self.assertIn("page limit", search["error"])

                with patch.object(http, "request", side_effect=pages) as refresh:
                    with self.assertRaisesRegex(ValueError, "page limit"):
                        stocktwits.refetch_datum(item, "pct_bullish")
                self.assertEqual(5, refresh.call_count)

    def test_deep_sample_can_reach_target_on_last_allowed_page(self):
        pages = [
            {
                "messages": [
                    self.message(i, "Bullish" if i > 12 else "Bearish")
                    for i in range(start, start + 30)
                ],
                "cursor": {"more": True, "max": start},
            }
            for start in (91, 66, 41, 16, 1)
        ]
        with patch.object(stocktwits, "_get_json", side_effect=pages), patch.object(stocktwits.time, "sleep"):
            search = stocktwits.search_stocktwits("$ACME", depth="deep")
        self.assertEqual(120, len(search["messages"]))
        self.assertNotIn("error", search)

        item = SimpleNamespace(
            metadata={"symbol": "ACME", "freshness_window": {"depth": "deep"}},
            url="https://example.com/ACME",
        )
        with patch.object(http, "request", side_effect=pages):
            refreshed = stocktwits.refetch_datum(item, "pct_bullish")
        self.assertEqual(90, refreshed["value"])
