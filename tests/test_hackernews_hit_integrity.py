import unittest
from unittest.mock import patch

from lib import hackernews


class HackerNewsHitIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.valid = {"objectID": "37", "title": "Python packaging", "points": 25, "num_comments": 4}
        self.malformed = {"objectID": "38", "title": "Python notebooks", "points": "unknown", "created_at_i": 10**20}

    def test_mixed_hits_keep_valid_search_results(self):
        with patch.object(hackernews.http, "request", return_value={"hits": [None, self.malformed, self.valid]}):
            response = hackernews.search_hackernews("Python", "2026-10-01", "2026-10-11")
        self.assertEqual([self.valid], response["hits"])

    def test_discovery_normalizes_optional_fields_and_keeps_other_stories(self):
        pages = [{"hits": [None, self.malformed]}, {"hits": [self.valid, {"objectID": "39", "title": None}]}]
        with patch.object(hackernews.http, "request", side_effect=pages):
            discovery = hackernews.fetch_discovery_listings("2026-10-01", "2026-10-11")
        items = {item["id"]: item for item in discovery["items"]}
        self.assertEqual({"38", "37"}, set(items))
        self.assertEqual({"points": 0, "comments": 0}, items["38"]["engagement"])
        self.assertIsNone(items["38"]["date"])
        self.assertEqual({"points": 25, "comments": 4}, items["37"]["engagement"])

    def test_invalid_envelope_is_a_source_error(self):
        with patch.object(hackernews.http, "request", return_value={"hits": None}):
            response = hackernews.search_hackernews("Python", "2026-10-01", "2026-10-11")
        self.assertEqual([], response["hits"])
        self.assertIn("response shape", response["error"])
