"""Tests for pinterest.py — ScrapeCreators Pinterest search module."""

import unittest
from unittest.mock import patch

from lib import normalize, pinterest


class TestSearchPinterestRequest(unittest.TestCase):
    """Pin the ScrapeCreators request contract.

    Regression guard: the SC Pinterest endpoint requires a `query` param.
    A prior version sent `keyword`, which the API rejects with
    400 bad_request ("You must provide a 'query' param"), making every
    Pinterest search silently return zero pins.
    """

    def test_uses_query_param_not_keyword(self):
        from lib import http as http_module
        with patch.object(http_module, "get") as mock_http_get:
            mock_http_get.return_value = {"pins": []}
            pinterest.search_pinterest(
                "robot vacuum", "2026-05-01", "2026-06-01",
                depth="default", token="fake-token",
            )
            self.assertEqual(mock_http_get.call_count, 1)
            params = mock_http_get.call_args.kwargs["params"]
            # The fix this test guards is the param *name* — SC requires `query`,
            # not `keyword`. Assert the contract only; the exact value is derived
            # from _extract_core_subject() and is that function's concern, not ours.
            self.assertIn("query", params)
            self.assertNotIn("keyword", params)
            self.assertTrue(params["query"])

    def test_no_token_skips_http_call(self):
        from lib import http as http_module
        with patch.object(http_module, "get") as mock_http_get:
            result = pinterest.search_pinterest(
                "robot vacuum", "2026-05-01", "2026-06-01", token=None,
            )
            mock_http_get.assert_not_called()
            self.assertEqual(result["items"], [])
            self.assertIn("error", result)

    def test_parses_pins_response_shape(self):
        from lib import http as http_module
        payload = {
            "pins": [
                {
                    "id": "123",
                    "description": "Robot vacuum that handles pet hair",
                    "link": "https://example.com/p/123",
                    "save_count": 42,
                    "pinner": {"username": "petowner"},
                },
            ],
        }
        with patch.object(http_module, "get") as mock_http_get:
            mock_http_get.return_value = payload
            result = pinterest.search_pinterest(
                "robot vacuum pet hair", "2026-05-01", "2026-06-01",
                depth="default", token="fake-token",
            )
            self.assertEqual(len(result["items"]), 1)
            item = result["items"][0]
            self.assertEqual(item["pin_id"], "123")
            self.assertEqual(item["engagement"]["saves"], 42)
            self.assertEqual(item["url"], "https://example.com/p/123")


class TestPinterestDates(unittest.TestCase):
    def test_created_at_formats_and_invalid_values(self):
        for value, expected in (
            ("Tue, 07 Jan 2025 18:23:09 +0000", "2025-01-07"),
            ("Tue, 07 Jan 2025 23:23:09", "2025-01-07"),
            ("2025-01-08T00:01:00+01:00", "2025-01-07"),
            (1750000000, "2025-06-15"), ("1750000000", "2025-06-15"),
            ("not a timestamp", None), ("2025-02-30", None), ([], None), (None, None),
        ):
            with self.subTest(value=value):
                item = pinterest._parse_items([{"created_at": value}], "desk")[0]
                self.assertEqual(item["date"], expected)

    def test_search_uses_inclusive_utc_days_and_keeps_undated_pins(self):
        pins = [
            {"id": "old", "created_at": "Fri, 01 May 2026 00:30:00 +0200"},
            {"id": "first", "created_at": "Thu, 30 Apr 2026 23:30:00 -0200"},
            {"id": "last", "created_at": "2026-05-31", "save_count": 5},
            {"id": "future", "created_at": "2026-06-01"},
            {"id": "undated"},
        ]
        window = ("2026-05-01", "2026-05-31")
        with patch.object(pinterest.http, "get", return_value={"pins": pins}):
            result = pinterest.search_pinterest("desk", *window, token="fake")
        items = pinterest.parse_pinterest_response(result)
        self.assertEqual([i["pin_id"] for i in items], ["last", "first", "undated"])
        item = normalize._normalize_pinterest("pinterest", items[1], 1, *window)
        self.assertEqual((item.published_at, item.date_confidence), ("2026-05-01", "high"))

    def test_stale_pins_do_not_exhaust_the_result_limit(self):
        pins = [{"created_at": "2025-01-01"}] * 10 + [{"id": "new", "created_at": "2026-05-03"}]
        with patch.object(pinterest.http, "get", return_value={"pins": pins}):
            result = pinterest.search_pinterest("desk", "2026-05-01", "2026-05-31", "quick", "fake")
        self.assertEqual([i["pin_id"] for i in result["items"]], ["new"])


if __name__ == "__main__":
    unittest.main()
