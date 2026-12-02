"""Regression: Threads engagement counts live in text_post_app_info.

ScrapeCreators' /v1/threads/search payload keeps like_count at the top level
but nests reply/repost/quote counters in `text_post_app_info`
(direct_reply_count, repost_count, quote_count), so reading top-level keys
alone zeroes every engagement metric except likes.
"""

from lib import threads


def test_nested_text_post_app_info_counts_are_read():
    items = threads._parse_items(
        [
            {
                "pk": "3658605407757558624",
                "caption": {"text": "mini umbrellas for stray cats"},
                "like_count": 5419,
                "taken_at": 1750359780,
                "user": {"username": "mahtabuddinit", "full_name": "Mahtab Uddin"},
                "text_post_app_info": {
                    "direct_reply_count": 75,
                    "repost_count": 200,
                    "quote_count": 59,
                },
            }
        ],
        "umbrellas",
    )

    assert len(items) == 1
    engagement = items[0]["engagement"]
    assert engagement["likes"] == 5419
    assert engagement["replies"] == 75
    assert engagement["reposts"] == 200
    assert engagement["quotes"] == 59


def test_top_level_counts_still_win_when_present():
    items = threads._parse_items(
        [
            {
                "id": "2",
                "text": "flat payload",
                "reply_count": 4,
                "repost_count": 5,
                "quote_count": 6,
                "text_post_app_info": {
                    "direct_reply_count": 99,
                    "repost_count": 99,
                },
            }
        ],
        "payload",
    )

    assert items[0]["engagement"]["replies"] == 4
    assert items[0]["engagement"]["reposts"] == 5
    assert items[0]["engagement"]["quotes"] == 6
