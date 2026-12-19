"""Regression: a malformed ``postedAt.timestamp`` must not abort the posts page."""

from lib import deepline


def _response(*posted_at):
    return {
        "status": "completed",
        "result": {
            "data": {
                "elements": [
                    {"id": index + 1, "content": f"post {index}", "postedAt": value}
                    for index, value in enumerate(posted_at)
                ]
            }
        },
    }


def test_out_of_range_timestamp_keeps_the_post_and_leaves_it_undated():
    # 1.76e18 ms is year ~55 million: well-formed JSON, meaningless date.
    parsed = deepline.parse_posts(_response({"timestamp": 1762000000000000000}))

    assert len(parsed["posts"]) == 1
    assert parsed["posts"][0]["text"] == "post 0"
    assert parsed["posts"][0]["date"] is None
    assert parsed["posts"][0]["timestamp"] is None


def test_negative_out_of_range_timestamp_is_undated():
    parsed = deepline.parse_posts(_response({"timestamp": -1762000000000000000}))

    assert parsed["posts"][0]["date"] is None


def test_float_millisecond_timestamp_is_dated():
    parsed = deepline.parse_posts(_response({"timestamp": 1762000000000.0}))

    assert parsed["posts"][0]["date"] == "2025-11-01"
    assert parsed["posts"][0]["timestamp"] == 1762000000000.0


def test_non_numeric_timestamps_are_undated_not_fatal():
    parsed = deepline.parse_posts(
        _response(
            {"timestamp": "1762000000000"},
            {"timestamp": True},
            {"timestamp": None},
        )
    )

    assert [post["date"] for post in parsed["posts"]] == [None, None, None]


def test_one_bad_timestamp_does_not_drop_sibling_posts():
    parsed = deepline.parse_posts(
        _response({"timestamp": 1762000000000}, {"timestamp": 1762000000000000000})
    )

    assert len(parsed["posts"]) == 2
    assert parsed["posts"][0]["date"] == "2025-11-01"
    assert parsed["posts"][1]["date"] is None
