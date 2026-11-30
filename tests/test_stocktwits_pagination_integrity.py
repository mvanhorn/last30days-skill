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
