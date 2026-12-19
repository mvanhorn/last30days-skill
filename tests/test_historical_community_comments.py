"""Evidence attached to a dated post has its own publication time."""

import pytest

from lib import hackernews, normalize, pipeline, schema


START = "2025-11-01"
END = "2025-11-20"
EARLY = "A useful reply that was already available on the cutoff."
LATE = "A later reply that should only appear in a later report."


@pytest.fixture(autouse=True)
def _no_reddit_kept_thread_comments():
    # Exercise the real final enrichment with only the transport stubbed.
    yield


def reddit_rows():
    return [
        {"date": "2025-11-21", "excerpt": LATE, "score": 90, "url": "https://reddit.com/r/a/comments/p/a/late"},
        {"date": "2025-11-21T00:30:00+01:00", "excerpt": EARLY, "score": 3, "url": "https://reddit.com/r/a/comments/p/a/early"},
    ]


def reddit_post(comments):
    return {"id": "p", "date": END, "title": "A community discussion",
            "url": "https://reddit.com/r/a/comments/p/", "selftext": "Opening post.",
            "top_comments": comments, "comment_insights": [c["excerpt"] for c in comments]}


def test_reddit_comments_are_filtered_before_building_the_report_text():
    rows = reddit_rows()
    raw = reddit_post(rows)
    item, = normalize.normalize_source_items("reddit", [raw], START, END)
    assert item.metadata["top_comments"] == [rows[1]]
    assert item.metadata["comment_insights"] == [EARLY]
    assert EARLY in item.body and LATE not in item.body and LATE not in item.snippet
    # A later report can still use both replies from the same cached response.
    later, = normalize.normalize_source_items("reddit", [raw], START, "2025-11-21")
    assert later.metadata["top_comments"] == rows
    assert later.metadata["comment_insights"] == [LATE, EARLY]


@pytest.mark.parametrize("replay", [True, False])
def test_reddit_final_enrichment_obeys_the_same_cutoff(monkeypatch, replay):
    rows = reddit_rows()
    item, = normalize.normalize_source_items("reddit", [reddit_post([])], START, END)
    evidence = {"top_comments": rows, "comment_insights": [LATE, EARLY]}
    record = [{"item_id": item.item_id, "metadata": evidence}]
    monkeypatch.setattr(pipeline.http, "fixture_source_replay", lambda _request: (replay, record))

    monkeypatch.setattr(pipeline.reddit_keyless, "_fetch_enrichment", lambda *args: evidence)
    result = pipeline._finalize_items_by_source({"reddit": [item]}, to_date=END)
    kept, = result["reddit"]
    assert kept.metadata["top_comments"] == [rows[1]]
    assert kept.metadata["comment_insights"] == [EARLY]
    assert len(evidence["top_comments"]) == 2


def test_hn_filters_before_firebase_order_and_quote_limit(monkeypatch):
    # The five highest-ranked children were all published after the cutoff.
    late = [{"id": n, "text": LATE, "author": "later", "created_at": "2025-11-21T00:00:00Z"}
            for n in range(10, 15)]
    early = {"id": 20, "text": EARLY, "author": "earlier", "created_at": "2025-11-21T00:30:00+01:00"}
    unknown = {"id": 30, "text": "Reply with no date.", "author": "reader"}
    children = [*late, unknown, early]
    monkeypatch.setattr(hackernews, "search_hackernews", lambda *a, **kw: {"hits": []})
    monkeypatch.setattr(hackernews, "parse_hackernews_response", lambda *a, **kw: [{"id": "5"}])
    monkeypatch.setattr(hackernews.http, "request", lambda *a, **kw: {"children": children})
    monkeypatch.setattr(hackernews, "_fetch_hn_kids", lambda _: [c["id"] for c in children])
    items, _ = pipeline._retrieve_stream_impl(
        topic="community", subquery=schema.SubQuery("primary", "community", "community", ["hackernews"]),
        source="hackernews", config={}, depth="quick", date_range=(START, END),
        runtime=schema.ProviderRuntime("local", "", ""), mock=False,
    )
    comment, = items[0]["top_comments"]
    assert comment["text"] == EARLY and comment["date"] == END
    assert comment["url"] == "https://news.ycombinator.com/item?id=20"
    assert items[0]["comment_insights"] == [EARLY]
    live = hackernews.enrich_top_stories([{"id": "5"}], depth="quick")
    assert [c["text"] for c in live[0]["top_comments"]] == [LATE] * 5
