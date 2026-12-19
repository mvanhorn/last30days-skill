"""Tests for Threads source module."""

import unittest

from lib import threads


class TestExtractCoreSubject(unittest.TestCase):
    """Test Threads query preprocessing."""

    def test_caps_verbose_planner_query_to_two_words(self):
        self.assertEqual(
            threads._extract_core_subject("AI video tools OR tutorials"),
            "ai video",
        )

    def test_caps_all_noise_fallback_to_two_words(self):
        self.assertEqual(
            threads._extract_core_subject("best practices and recommendations"),
            "best practices",
        )


class TestThreadsEngagement(unittest.TestCase):
    def test_nested_counts_feed_repost_boost(self):
        row = {"text": "rain", "like_count": 1}
        baseline = threads._parse_items([row], "umbrellas")[0]
        row["text_post_app_info"] = {
            "direct_reply_count": 75, "repost_count": 200,
            "quote_count": 59, "reshare_count": 260,
        }
        item = threads._parse_items([row], "umbrellas")[0]
        self.assertEqual(item["engagement"], {
            "likes": 1, "replies": 75, "reposts": 200, "quotes": 59,
        })
        self.assertGreater(item["relevance"], baseline["relevance"])

    def test_top_level_zero_and_aliases_take_precedence(self):
        row = {
            "like_count": 0, "likes": 70, "reply_count": None, "replies": 0,
            "repost_count": 0, "reposts": 55, "quote_count": 3,
            "text_post_app_info": {
                "direct_reply_count": 20, "repost_count": 99, "quote_count": 80,
            },
        }
        self.assertEqual(threads._parse_items([row], "rain")[0]["engagement"], {
            "likes": 0, "replies": 0, "reposts": 0, "quotes": 3,
        })

    def test_invalid_nested_fields_do_not_break_ranking(self):
        rows = [
            {"likes": 1, "text_post_app_info": ["bad"]},
            {"repost_count": None, "text_post_app_info": {"repost_count": "4"}},
            {"text_post_app_info": {"repost_count": {}}},
            {"reposts": 1.5, "text_post_app_info": {"repost_count": 10**400}},
        ]
        items = threads._parse_items(rows, "rain")
        self.assertEqual([i["engagement"]["reposts"] for i in items], [0, 4, 0, 0])


if __name__ == "__main__":
    unittest.main()
