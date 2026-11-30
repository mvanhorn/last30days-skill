import unittest
from unittest.mock import patch

from lib import devto


class DevtoEngagementCountsTest(unittest.TestCase):
    def setUp(self):
        self.malformed = {
            "id": 1,
            "title": "Python tools for CLI builds",
            "url": "https://example.com/malformed",
            "published_at": "2026-10-06T00:00:00Z",
            "public_reactions_count": "unavailable",
            "positive_reactions_count": "3",
            "comments_count": {"unexpected": True},
        }
        self.valid = {
            "id": 2,
            "title": "Python tools for testing",
            "url": "https://example.com/valid",
            "published_at": "2026-10-07T00:00:00Z",
            "public_reactions_count": 10,
            "comments_count": 4,
        }

    def test_malformed_count_does_not_abort_historical_search(self):
        with (
            patch.object(devto, "_is_historical", return_value=True),
            patch.object(devto, "_fetch_rows", return_value=[self.malformed, self.valid]),
        ):
            result = devto.search_devto("Python tools", "2026-10-01", "2026-10-11", tags=["python"])
        self.assertEqual({1, 2}, {article["id"] for article in result["articles"]})

    def test_optional_metrics_fall_back_independently(self):
        result = devto.parse_devto_response({"articles": [self.malformed, self.valid]})
        self.assertEqual(
            [{"reactions": 3, "comments": 0}, {"reactions": 10, "comments": 4}],
            [article["engagement"] for article in result],
        )
