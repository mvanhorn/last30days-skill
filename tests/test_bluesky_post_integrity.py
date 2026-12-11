import unittest

from lib import bluesky


class BlueskyPostIntegrityTest(unittest.TestCase):
    def test_non_post_rows_do_not_discard_valid_neighbors(self):
        valid = {
            "uri": "at://did:example:test/app.bsky.feed.post/first",
            "record": {"text": "An ordinary post"},
            "author": {"handle": "test.example"},
            "likeCount": 2,
        }
        items = bluesky.parse_bluesky_response({"posts": [None, "unavailable", valid]})
        self.assertEqual(["https://bsky.app/profile/test.example/post/first"], [item["url"] for item in items])

    def test_optional_fields_do_not_discard_a_post(self):
        post = {
            "uri": "at://did:example:test/app.bsky.feed.post/first",
            "record": {"text": "An ordinary post"},
            "author": {"handle": "test.example", "displayName": ["unavailable"]},
            "likeCount": "unavailable",
            "repostCount": -5,
            "replyCount": 4,
            "quoteCount": True,
        }
        [item] = bluesky.parse_bluesky_response({"posts": [post]})
        self.assertEqual("test.example", item["display_name"])
        self.assertEqual({"likes": 0, "reposts": 0, "replies": 4, "quotes": 0}, item["engagement"])

    def test_null_optional_objects_have_empty_defaults(self):
        [item] = bluesky.parse_bluesky_response({"posts": [{"record": "unknown", "author": ["unknown"]}]})
        self.assertEqual("", item["text"])
        self.assertEqual("", item["handle"])
