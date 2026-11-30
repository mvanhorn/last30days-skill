"""Source timestamps use the same inclusive UTC days as the research window."""

import pytest

from lib import normalize, schema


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
