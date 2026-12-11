"""Source timestamps use the same inclusive UTC days as the research window."""

import pytest

from lib import fusion, normalize, rerank, schema, signals


@pytest.mark.parametrize(
    ("publication", "kept"),
    [
        ("2026-11-24T23:15:00Z", True),
        ("2026-11-25T00:30:00+02:00", True),
        ("2026-11-24T23:30:00-02:00", False),
        ("2026-11-24", True),
    ],
)
def test_youtube_date_filter_uses_publication_utc_day(publication, kept):
    items = normalize.normalize_source_items(
        "youtube",
        [{"id": "video1", "title": "SQLite backup", "date": publication,
          "url": "https://www.youtube.com/watch?v=video1"}],
        "2026-11-20",
        "2026-11-24",
        freshness_mode="strict_recent",
    )
    assert bool(items) is kept
    if kept:
        assert items[0].published_at == publication


def test_older_reddit_thread_survives_a_matching_comment_on_last_utc_day():
    item = schema.SourceItem(
        item_id="R1",
        source="reddit",
        title="SQLite backup",
        body="",
        url="https://www.reddit.com/r/sqlite/comments/1/example/",
        published_at="2026-11-01",
        metadata={"matched_comment_date": "2026-11-25T00:30:00+02:00"},
    )
    assert normalize.filter_by_date_range(
        [item], "2026-11-20", "2026-11-24", require_date=True
    ) == [item]


@pytest.mark.parametrize("source", ["youtube", "reddit"])
def test_last_day_timestamp_ranks_like_its_utc_date(source):
    start, end = "2026-11-20", "2026-11-24"
    plan = schema.QueryPlan(
        "news", "strict_recent", "none", "SQLite",
        [schema.SubQuery("primary", "SQLite", "SQLite", [source])], {source: 1.0},
    )
    scores = []
    for timestamp in (end, "2026-11-25T00:30:00+02:00"):
        row = {"id": "a", "title": "SQLite", "date": timestamp, "url": "https://example.com/a"}
        if source == "reddit":
            row["date"] = "2026-11-01"
            row["matched_comment"] = {"date": timestamp, "url": "https://example.com/reply"}
        items = normalize.normalize_source_items(source, [row], start, end, "strict_recent")
        [item] = signals.annotate_stream(
            items, "SQLite", "strict_recent", reference_date=end, max_days=4
        )
        if source == "youtube":
            assert item.published_at == timestamp
            assert item.date_confidence == "high"
            assert item.freshness == 100
            assert signals._item_to_rust_signal(item)["published_at"] == end
        else:
            assert item.published_at == "2026-11-01"
            assert item.metadata["matched_comment_date"] == timestamp
        [candidate] = fusion.weighted_rrf(
            {("primary", source): [item]}, plan, pool_limit=5, range_from=start, range_to=end
        )
        assert not schema.candidate_out_of_window(candidate)
        scores.append(rerank._final_score(candidate))
    assert scores[0] == scores[1] > 0
