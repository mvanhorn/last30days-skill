"""Comment limits count usable replies from the provider page already in hand."""

from unittest.mock import Mock

import pytest

from lib import http, instagram, normalize, tiktok, youtube_yt


def _fetch(lane, limit):
    if lane == "instagram":
        return instagram._fetch_post_comments("https://www.instagram.com/p/example/", "dummy", limit)
    if lane == "youtube":
        return youtube_yt._fetch_video_comments("dQw4w9WgXcQ", "dummy", limit)
    url = "https://www.tiktok.com/@coffee/video/7412345678901234567"
    if lane == "tiktok-public":
        return tiktok._fetch_public_comments(url, max_comments=limit)
    return tiktok._fetch_post_comments(url, "dummy", limit)


@pytest.mark.parametrize("lane", ["instagram", "tiktok", "tiktok-public", "youtube"])
def test_comments_fill_the_limit_from_one_response_in_source_order(monkeypatch, lane):
    source = "tiktok" if lane == "tiktok-public" else lane
    score_key = {"instagram": "comment_like_count", "tiktok": "digg_count", "youtube": "likes"}[source]
    rows = [
        None,
        {"text": "", score_key: 1000},
        {"text": " \t ", score_key: 999},
        {"text": {"media": "image"}, score_key: 998},
        {"text": "  First on the page.  ", score_key: "9"},
        {"text": "Highest by likes.", score_key: "12"},
        {"text": "Equal likes, later on the page.", score_key: 12},
        {"text": "No vote count yet.", score_key: None},
    ]
    get = Mock(return_value={"comments": rows})
    monkeypatch.setattr(http, "get", get)
    monkeypatch.setattr(youtube_yt, "_ytdlp_comments_result", lambda *_: ([], False))
    comments = _fetch(lane, 2)
    get.assert_called_once()

    item, = normalize.normalize_source_items(source, [{
        "id": "example", "date": "2026-11-19", "top_comments": comments,
    }], "2026-11-01", "2026-11-30")
    stored = [(row["excerpt"], row["score"]) for row in item.metadata["top_comments"]]
    if lane == "youtube":
        assert stored == [("First on the page.", 9), ("Highest by likes.", 12)]
    else:
        assert stored == [("Highest by likes.", 12), ("Equal likes, later on the page.", 12)]


def test_youtube_fallback_keeps_the_first_nonblank_supported_text_field(monkeypatch):
    monkeypatch.setattr(youtube_yt, "_ytdlp_comments_result", lambda *_: ([], False))
    get = Mock(return_value={"data": [
        {"text": "   ", "body": "Body from a legacy response."},
        {"text": 7, "body": "", "content": "Content from a legacy response."},
        {"text": "Later reply."},
    ]})
    monkeypatch.setattr(http, "get", get)
    assert [c["text"] for c in _fetch("youtube", 2)] == [
        "Body from a legacy response.", "Content from a legacy response.",
    ]
    get.assert_called_once()


@pytest.mark.parametrize("rows,limit", [
    ({"error": "unavailable"}, 2), ([None, {"text": "\n"}], 2), ([{"text": "A reply."}], 0),
])
def test_unusable_page_or_zero_slots_has_no_comments(rows, limit):
    assert normalize.select_text_comments(rows, limit, like_key="likes") == []
