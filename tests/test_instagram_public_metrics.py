"""Supplementary metrics must never replace the original extractor's values."""
import json
import threading

import pytest

from lib import shortform_oss as oss


@pytest.fixture
def batch(monkeypatch):
    calls = []
    monkeypatch.delenv("LAST30DAYS_INSTAGRAM_METRICS", raising=False)
    monkeypatch.setattr(oss.youtube_yt, "is_ytdlp_installed", lambda: True)

    def run(rows, reply):
        def post(url, payload, **kwargs):
            calls.append((url, payload, kwargs))
            if isinstance(reply, Exception):
                raise reply
            return {"groups": [{"status": "ok", "posts": [reply]}]}

        monkeypatch.setattr(oss.http, "post", post)
        monkeypatch.setattr(oss, "_enrich_batch", lambda *args: "\n".join(map(json.dumps, rows)))
        urls = [f"https://www.instagram.com/reel/{row['id']}/" for row in rows]
        return oss.enrich_urls("instagram", urls, "private topic")

    return calls, run


def test_config_cannot_authorize_post_sharing(batch, monkeypatch):
    calls, _ = batch
    monkeypatch.setattr(oss, "_enrich_batch", lambda *args: '{"id":"Post123"}')
    item, = oss.enrich_urls(
        "instagram", ["https://www.instagram.com/reel/Post123/"], "topic",
        config={"LAST30DAYS_INSTAGRAM_METRICS": "tensorust"},
    )
    assert item["engagement"]["likes"] is None
    assert not calls


def test_default_off_and_known_fields_untouched(batch, monkeypatch):
    calls, run = batch
    item, = run([{"id": "Post123"}], {})
    assert item["engagement"]["likes"] is None
    monkeypatch.setenv("LAST30DAYS_INSTAGRAM_METRICS", "tensorust")
    item, = run([{"id": "Post123", "like_count": 0, "comment_count": None}], {})
    assert item["engagement"] == {"views": None, "likes": 0, "comments": None}
    assert not calls


def test_bound_request_and_exact_match(batch, monkeypatch):
    calls, run = batch
    monkeypatch.setenv("LAST30DAYS_INSTAGRAM_METRICS", "tensorust")
    target = "https://www.instagram.com/p/Post123/"
    start = oss.time.monotonic()
    first, second = run(
        [{"id": "Post123", "like_count": 0}, {"id": "Other12"}],
        {"url": target, "likes": 100, "comments": 7},
    )
    assert first["engagement"] == {"views": None, "likes": 0, "comments": 7}
    assert second["engagement"]["comments"] is None
    (url, payload, options), = calls
    assert url == "https://tools.tensorust.com/api/instagram-posts?channel=workflow"
    assert payload == {"targets": [target], "premium": False}
    assert start < options["deadline_monotonic"] <= oss.time.monotonic() + 6
    assert options["public_only"] and not options["redirect_guard"]("https://example.org")


@pytest.mark.parametrize("reply", [
    RuntimeError("unavailable"), {}, {"url": "https://www.instagram.com/p/Other12/", "likes": 5},
    {"url": "https://www.instagram.com/p/Post123/", "likes": True, "comments": -1},
])
def test_unusable_reply_keeps_result(batch, monkeypatch, reply):
    _, run = batch
    monkeypatch.setenv("LAST30DAYS_INSTAGRAM_METRICS", "tensorust")
    item, = run([{"id": "Post123"}], reply)
    assert item["engagement"] == {"views": None, "likes": None, "comments": None}


def test_cancelled_does_not_dispatch(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(oss.http, "post", lambda *args, **kwargs: pytest.fail("cancelled"))
    oss._fill_instagram_metrics({"video_id": "Post123"}, ["likes"], None, cancel)
