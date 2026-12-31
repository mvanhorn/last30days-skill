"""Tests for store.py - SQLite research accumulator and watchlist storage."""

import json
import sqlite3
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

# Import the module under test

import store
from lib import schema

@pytest.fixture


def temp_db(tmp_path):
    """Create a temporary database for testing."""
    db_path = tmp_path / "test_store.db"

    # Override the database path
    original_override = store._db_override
    store._db_override = db_path

    # Initialize fresh database
    store.init_db()

    yield db_path

    # Cleanup
    store._db_override = original_override
    if db_path.exists():
        db_path.unlink()

@pytest.fixture


def sample_report():
    """Create a sample Report with multiple sources including HN and Polymarket."""
    return schema.report_from_dict({
        "topic": "Test Topic",
        "range_from": "2026-01-01",
        "range_to": "2026-04-03",
        "generated_at": "2026-04-03T00:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "gemini",
            "planner_model": "gemini-2.0-flash-exp",
            "rerank_model": "gemini-2.0-flash-exp",
        },
        "query_plan": {
            "intent": "test",
            "freshness_mode": "recent",
            "cluster_mode": "standard",
            "raw_topic": "test",
            "subqueries": [],
            "source_weights": {},
        },
        "clusters": [],
        "ranked_candidates": [
            {
                "candidate_id": "c-r1",
                "item_id": "R1",
                "source": "reddit",
                "title": "Test Reddit Post",
                "url": "https://reddit.com/r/test/1",
                "snippet": "Reddit snippet",
                "subquery_labels": ["primary"],
                "native_ranks": {"reddit": 1},
                "local_relevance": 0.8,
                "freshness": 100,
                "engagement": 50.0,
                "source_quality": 0.8,
                "rrf_score": 1.0,
                "final_score": 0.8,
                "explanation": "Reddit snippet",
                "source_items": [
                    {
                        "item_id": "R1",
                        "source": "reddit",
                        "title": "Test Reddit Post",
                        "body": "Reddit discussion content",
                        "url": "https://reddit.com/r/test/1",
                        "author": "testuser",
                        "engagement_score": 50.0,
                        "local_relevance": 0.8,
                        "snippet": "Reddit snippet",
                    }
                ],
            },
            {
                "candidate_id": "c-x1",
                "item_id": "X1",
                "source": "x",
                "title": "Test X Post",
                "url": "https://x.com/test/status/1",
                "snippet": "X snippet",
                "subquery_labels": ["primary"],
                "native_ranks": {"x": 1},
                "local_relevance": 0.85,
                "freshness": 100,
                "engagement": 75.0,
                "source_quality": 0.8,
                "rrf_score": 1.0,
                "final_score": 0.85,
                "explanation": "X snippet",
                "source_items": [
                    {
                        "item_id": "X1",
                        "source": "x",
                        "title": "Test X Post",
                        "body": "X post content",
                        "url": "https://x.com/test/status/1",
                        "author": "xuser",
                        "engagement_score": 75.0,
                        "local_relevance": 0.85,
                        "snippet": "X snippet",
                    }
                ],
            },
        ],
        "items_by_source": {
            "reddit": [
                {
                    "item_id": "R1",
                    "source": "reddit",
                    "title": "Test Reddit Post",
                    "body": "Reddit discussion content",
                    "url": "https://reddit.com/r/test/1",
                    "author": "testuser",
                    "engagement_score": 50.0,
                    "local_relevance": 0.8,
                    "snippet": "Reddit snippet",
                }
            ],
            "x": [
                {
                    "item_id": "X1",
                    "source": "x",
                    "title": "Test X Post",
                    "body": "X post content",
                    "url": "https://x.com/test/status/1",
                    "author": "xuser",
                    "engagement_score": 75.0,
                    "local_relevance": 0.85,
                    "snippet": "X snippet",
                }
            ],
            "hackernews": [
                {
                    "item_id": "HN1",
                    "source": "hackernews",
                    "title": "Test HN Story",
                    "body": "HN story content with comments",
                    "url": "https://news.ycombinator.com/item?id=12345",
                    "author": "hnuser",
                    "engagement_score": 120.0,
                    "local_relevance": 0.9,
                    "snippet": "HN snippet",
                }
            ],
            "polymarket": [
                {
                    "item_id": "PM1",
                    "source": "polymarket",
                    "title": "Will event happen?",
                    "body": "Yes: 64% / No: 36%",
                    "url": "https://polymarket.com/event/test-event",
                    "author": None,
                    "engagement_score": 342000.0,
                    "local_relevance": 0.7,
                    "snippet": "Prediction market",
                }
            ],
        },
        "errors_by_source": {},
        "warnings": [],
    })

# === Tests for findings_from_report() ===


@pytest.mark.parametrize("returning", [False, True])
@pytest.mark.parametrize("ranked", [False, True])
def test_fx_release_identity_preserves_shared_citations(temp_db, sample_report, monkeypatch, ranked, returning):
    monkeypatch.setattr(store, "_SUPPORTS_RETURNING", returning)
    topic = store.add_topic("calendar")["id"]
    url = "https://example.test/calendar"

    def save(events):
        items = [
            schema.SourceItem(key, "fxmacrodata", key, key, url, metadata={"event_key": key})
            for key in events
        ]
        sample_report.items_by_source = {"fxmacrodata": items}
        sample_report.ranked_candidates = [
            schema.Candidate(item.item_id, item.item_id, item.source, item.title, url, "", [], {},
                             1, 100, 0, 1, 1, source_items=[item])
            for item in items
        ] if ranked else []
        findings = store.findings_from_report(sample_report)
        assert len(findings) == len(set(events))
        assert all(f["source_url"] == url for f in findings)
        run = store.record_run(topic)
        return store.store_findings(run, topic, findings, count_by_topic=True)

    assert save(["inflation", "employment", "employment"]) == {"new": 2, "updated": 0}
    assert save(["inflation", "rates"]) == {"new": 1, "updated": 1}
    delta = store.compute_topic_delta(topic)
    assert {key: [row["source_title"] for row in entries] for key, entries in delta["findings"].items()} == {
        "continued": ["inflation"], "new": ["rates"], "dropped": ["employment"],
    }
    assert [f["source_url"] for f in store.get_new_findings(topic)] == [url] * 3


def test_findings_from_report_processes_all_sources(sample_report):
    """Test that findings_from_report extracts items from all sources in items_by_source."""
    findings = store.findings_from_report(sample_report)
    
    # Should have 4 findings (reddit + x + hackernews + polymarket)
    assert len(findings) == 4
    
    # Check all sources are present
    sources = {f["source"] for f in findings}
    assert sources == {"reddit", "x", "hackernews", "polymarket"}


def test_findings_from_report_includes_hackernews(sample_report):
    """Test that HN items are extracted correctly (PR #85 feature)."""
    findings = store.findings_from_report(sample_report)
    
    hn_findings = [f for f in findings if f["source"] == "hackernews"]
    assert len(hn_findings) == 1
    
    hn = hn_findings[0]
    assert hn["source_url"] == "https://news.ycombinator.com/item?id=12345"
    assert hn["source_title"] == "Test HN Story"
    assert hn["engagement_score"] == 120.0
    assert hn["relevance_score"] == 0.9
    assert "HN story content" in hn["content"]


def test_findings_from_report_includes_polymarket(sample_report):
    """Test that Polymarket items are extracted correctly (PR #85 feature)."""
    findings = store.findings_from_report(sample_report)
    
    pm_findings = [f for f in findings if f["source"] == "polymarket"]
    assert len(pm_findings) == 1
    
    pm = pm_findings[0]
    assert pm["source_url"] == "https://polymarket.com/event/test-event"
    assert pm["source_title"] == "Will event happen?"
    assert pm["engagement_score"] == 342000.0
    assert pm["relevance_score"] == 0.7
    assert "Yes: 64%" in pm["content"]


def test_findings_from_report_respects_limit(sample_report):
    """The limit applies across ranked and supplemental sources."""
    findings = store.findings_from_report(sample_report, limit=2)
    assert [(f["source"], f["source_url"]) for f in findings] == [
        ("reddit", "https://reddit.com/r/test/1"),
        ("x", "https://x.com/test/status/1"),
    ]


def test_findings_from_report_handles_empty_sources():
    """Test that empty sources in items_by_source don't cause issues."""
    report = schema.report_from_dict({
        "topic": "Test",
        "range_from": "2026-01-01",
        "range_to": "2026-04-03",
        "generated_at": "2026-04-03T00:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "gemini",
            "planner_model": "gemini-2.0-flash-exp",
            "rerank_model": "gemini-2.0-flash-exp",
        },
        "query_plan": {
            "intent": "test",
            "freshness_mode": "recent",
            "cluster_mode": "standard",
            "raw_topic": "test",
            "subqueries": [],
            "source_weights": {},
        },
        "clusters": [],
        "ranked_candidates": [],
        "items_by_source": {
            "reddit": [],
            "x": [],
            "hackernews": [],
            "polymarket": [],
        },
        "errors_by_source": {},
        "warnings": [],
    })
    
    findings = store.findings_from_report(report)
    assert len(findings) == 0


def test_findings_from_report_handles_missing_fields():
    """Test that missing optional fields (author, snippet) are handled gracefully."""
    report = schema.report_from_dict({
        "topic": "Test",
        "range_from": "2026-01-01",
        "range_to": "2026-04-03",
        "generated_at": "2026-04-03T00:00:00Z",
        "provider_runtime": {
            "reasoning_provider": "gemini",
            "planner_model": "gemini-2.0-flash-exp",
            "rerank_model": "gemini-2.0-flash-exp",
        },
        "query_plan": {
            "intent": "test",
            "freshness_mode": "recent",
            "cluster_mode": "standard",
            "raw_topic": "test",
            "subqueries": [],
            "source_weights": {},
        },
        "clusters": [],
        "ranked_candidates": [],
        "items_by_source": {
            "hackernews": [
                {
                    "item_id": "R1",
                    "source": "hackernews",
                    "title": "Test",
                    "body": "Content",
                    "url": "https://news.ycombinator.com/item?id=1",
                    "author": None,  # Missing author
                    "engagement_score": None,  # Missing engagement
                    "local_relevance": None,  # Missing relevance
                    "snippet": None,  # Missing snippet
                }
            ],
        },
        "errors_by_source": {},
        "warnings": [],
    })
    
    findings = store.findings_from_report(report)
    assert len(findings) == 1
    
    f = findings[0]
    assert f["author"] == ""
    assert f["engagement_score"] == 0.0
    assert f["relevance_score"] == 0.5
    assert f["summary"] == "Content"  # Falls back to body


def test_findings_from_report_merges_duplicate_url_scores(sample_report):
    """Duplicate candidate URLs merge higher engagement and relevance into the first finding."""
    duplicate_candidate = schema.Candidate(
        candidate_id="c-r2",
        item_id="R2",
        source="reddit",
        title="Duplicate Reddit Post",
        url="https://reddit.com/r/test/1",
        snippet="Higher engagement copy",
        subquery_labels=["secondary"],
        native_ranks={"reddit": 2},
        local_relevance=0.95,
        freshness=100,
        engagement=125.0,
        source_quality=0.8,
        rrf_score=0.9,
        final_score=0.95,
        explanation="Duplicate copy with higher engagement",
        source_items=[],
    )
    sample_report.ranked_candidates.append(duplicate_candidate)

    findings = store.findings_from_report(sample_report)
    reddit_findings = [
        f for f in findings if f["source_url"] == "https://reddit.com/r/test/1"
    ]
    assert len(reddit_findings) == 1
    assert reddit_findings[0]["source_title"] == "Test Reddit Post"
    assert reddit_findings[0]["engagement_score"] == 125.0
    assert reddit_findings[0]["relevance_score"] == 0.95


# === Tests for store_findings() ===


def test_store_findings_basic(temp_db, sample_report):
    """Test basic storage of findings."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    
    findings = store.findings_from_report(sample_report)
    counts = store.store_findings(run_id, topic["id"], findings)
    
    assert counts["new"] == 4
    assert counts["updated"] == 0
    
    # Verify in database
    conn = sqlite3.connect(str(temp_db))
    total = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
    assert total == 4
    conn.close()


def test_store_findings_deduplicates_by_url(temp_db, sample_report):
    """Test that duplicate URLs are detected and updated, not duplicated."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    
    findings = store.findings_from_report(sample_report)
    
    # Store once
    counts1 = store.store_findings(run_id, topic["id"], findings)
    assert counts1["new"] == 4
    assert counts1["updated"] == 0
    
    # Store again (same URLs)
    counts2 = store.store_findings(run_id, topic["id"], findings)
    assert counts2["new"] == 0
    assert counts2["updated"] == 4
    
    # Verify total count didn't double
    conn = sqlite3.connect(str(temp_db))
    total = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
    assert total == 4
    conn.close()


def test_store_findings_updates_engagement_on_resighting(temp_db, sample_report):
    """Test that re-sighting a finding updates engagement score if higher."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    
    findings = store.findings_from_report(sample_report)
    
    # Store with initial engagement
    store.store_findings(run_id, topic["id"], findings)
    
    # Modify engagement score for HN finding
    hn_finding = next(f for f in findings if f["source"] == "hackernews")
    hn_finding["engagement_score"] = 200.0  # Higher than original 120.0
    
    # Store again
    store.store_findings(run_id, topic["id"], [hn_finding])
    
    # Verify engagement was updated
    conn = sqlite3.connect(str(temp_db))
    score = conn.execute(
        "SELECT engagement_score FROM findings WHERE source='hackernews'"
    ).fetchone()[0]
    assert score == 200.0
    conn.close()


def test_store_findings_increments_sighting_count(temp_db, sample_report):
    """Test that re-sighting increments sighting_count."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    
    findings = store.findings_from_report(sample_report)
    
    # Store once
    store.store_findings(run_id, topic["id"], findings)
    
    # Store again
    store.store_findings(run_id, topic["id"], findings)
    
    # Verify sighting_count
    conn = sqlite3.connect(str(temp_db))
    counts = conn.execute(
        "SELECT sighting_count FROM findings"
    ).fetchall()
    
    for (count,) in counts:
        assert count == 2  # Seen twice
    conn.close()


def test_store_findings_upserts_on_concurrent_duplicate_url(temp_db, monkeypatch):
    """A stale dedup read (a concurrent run that inserted the same URL between
    our SELECT and INSERT) must upsert, not raise IntegrityError and lose the
    whole batch. Regression for the SELECT-then-INSERT race in store_findings."""
    topic = store.add_topic("Test Topic")
    finding = {
        "source": "reddit",
        "source_url": "https://reddit.com/race",
        "source_title": "Race",
        "engagement_score": 5.0,
    }

    # First run inserts the URL.
    run1 = store.record_run(topic["id"], source_mode="v3")
    store.store_findings(run1, topic["id"], [finding])

    # Force the dedup lookup to miss the now-existing URL, so store_findings
    # takes the INSERT path for a row that is already present — exactly what a
    # racing writer's stale read produces.
    real_connect = store._connect
    dedup_prefix = (
        "SELECT id, source_url, engagement_score FROM findings WHERE source_url IN"
    )

    class StaleReadConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            if sql.strip().startswith(dedup_prefix):
                return self._conn.execute(
                    "SELECT id, source_url, engagement_score FROM findings WHERE 0"
                )
            return self._conn.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(
        store, "_connect", lambda *a, **k: StaleReadConn(real_connect(*a, **k))
    )

    run2 = store.record_run(topic["id"], source_mode="v3")
    # Without ON CONFLICT this raises sqlite3.IntegrityError on the UNIQUE
    # source_url and rolls back the batch.
    counts = store.store_findings(run2, topic["id"], [{**finding, "engagement_score": 9.0}])

    # The conflict-resolved row is an update, not a new finding. The counters
    # must reflect that, not inflate findings_new.
    assert counts == {"new": 0, "updated": 1}

    conn = sqlite3.connect(str(temp_db))
    rows = conn.execute(
        "SELECT engagement_score, sighting_count FROM findings WHERE source_url = ?",
        ("https://reddit.com/race",),
    ).fetchall()
    run_counts = conn.execute(
        "SELECT findings_new, findings_updated FROM research_runs WHERE id = ?",
        (run2,),
    ).fetchone()
    conn.close()

    assert len(rows) == 1  # not duplicated, not crashed
    assert rows[0][0] == 9.0  # engagement upgraded via max()
    assert rows[0][1] == 2  # sighting_count bumped by the conflict update
    assert run_counts == (0, 1)  # research_runs counters not inflated


def test_store_findings_collapses_duplicate_urls_within_batch(temp_db):
    """Duplicate URLs within the same batch must not self-conflict or inflate sighting_count."""
    topic = store.add_topic("Test Topic")
    run1 = store.record_run(topic["id"], source_mode="v3")
    batch = [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/dup",
            "source_title": "First",
            "engagement_score": 25.0,
            "relevance_score": 0.6,
        },
        {
            "source": "reddit",
            "source_url": "https://reddit.com/dup",
            "source_title": "Second",
            "engagement_score": 10.0,
            "relevance_score": 0.9,
        },
    ]

    counts1 = store.store_findings(run1, topic["id"], batch)
    assert counts1 == {"new": 1, "updated": 0}

    conn = sqlite3.connect(str(temp_db))
    finding_row = conn.execute(
        "SELECT source_title, engagement_score, relevance_score, sighting_count "
        "FROM findings WHERE source_url = ?",
        ("https://reddit.com/dup",),
    ).fetchone()
    sighting_row = conn.execute(
        "SELECT engagement_score, relevance_score FROM finding_sightings WHERE source_url = ?",
        ("https://reddit.com/dup",),
    ).fetchone()
    conn.close()

    assert finding_row == ("First", 25.0, 0.9, 1)
    assert sighting_row == (25.0, 0.9)

    run2 = store.record_run(topic["id"], source_mode="v3")
    counts2 = store.store_findings(run2, topic["id"], batch)
    assert counts2 == {"new": 0, "updated": 1}

    conn = sqlite3.connect(str(temp_db))
    sighting_count = conn.execute(
        "SELECT sighting_count FROM findings WHERE source_url = ?",
        ("https://reddit.com/dup",),
    ).fetchone()[0]
    conn.close()
    assert sighting_count == 2


def test_store_findings_conflict_upsert_coalesces_null_engagement(temp_db, monkeypatch):
    """Conflict upsert against a row with NULL engagement_score must upgrade to the new score."""
    topic = store.add_topic("Test Topic")
    run1 = store.record_run(topic["id"], source_mode="v3")
    conn = sqlite3.connect(str(temp_db))
    conn.execute(
        "INSERT INTO findings (run_id, topic_id, source, source_url, source_title, engagement_score) "
        "VALUES (?, ?, 'reddit', 'https://reddit.com/null-eng', 'Null Eng', NULL)",
        (run1, topic["id"]),
    )
    conn.commit()
    conn.close()

    real_connect = store._connect
    dedup_prefix = (
        "SELECT id, source_url, engagement_score FROM findings WHERE source_url IN"
    )

    class StaleReadConn:
        def __init__(self, wrapped):
            self._conn = wrapped

        def execute(self, sql, params=()):
            if sql.strip().startswith(dedup_prefix):
                return self._conn.execute(
                    "SELECT id, source_url, engagement_score FROM findings WHERE 0"
                )
            return self._conn.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(
        store, "_connect", lambda *a, **k: StaleReadConn(real_connect(*a, **k))
    )

    run2 = store.record_run(topic["id"], source_mode="v3")
    counts = store.store_findings(
        run2,
        topic["id"],
        [
            {
                "source": "reddit",
                "source_url": "https://reddit.com/null-eng",
                "source_title": "Null Eng",
                "engagement_score": 14.0,
            }
        ],
    )
    assert counts == {"new": 0, "updated": 1}

    conn = sqlite3.connect(str(temp_db))
    score = conn.execute(
        "SELECT engagement_score FROM findings WHERE source_url = ?",
        ("https://reddit.com/null-eng",),
    ).fetchone()[0]
    conn.close()
    assert score == 14.0



def test_store_findings_skips_items_without_url(temp_db):
    """Test that findings without URLs are skipped."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    
    findings = [
        {
            "source": "reddit",
            "source_url": None,  # Missing URL
            "source_title": "Test",
            "content": "Content",
        },
        {
            "source": "reddit",
            "source_url": "https://reddit.com/1",  # Has URL
            "source_title": "Test 2",
            "content": "Content 2",
        },
    ]
    
    counts = store.store_findings(run_id, topic["id"], findings)
    
    # Only the one with URL should be stored
    assert counts["new"] == 1


def test_init_db_creates_finding_sightings_table(temp_db):
    """Test that the per-run sightings ledger is available on fresh databases."""
    conn = sqlite3.connect(str(temp_db))
    table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='finding_sightings'"
    ).fetchone()
    columns = {
        row[1]: row[3]
        for row in conn.execute("PRAGMA table_info(finding_sightings)").fetchall()
    }
    conn.close()

    assert table is not None
    assert columns["finding_id"] == 1


def test_store_findings_records_sightings_for_new_findings(temp_db):
    """Test that each stored finding is linked to the run that observed it."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    findings = [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/1",
            "source_title": "Reddit 1",
            "content": "Content 1",
            "engagement_score": 10.0,
            "relevance_score": 0.7,
        },
        {
            "source": "x",
            "source_url": "https://x.com/a/status/1",
            "source_title": "X 1",
            "content": "Content 2",
            "engagement_score": 20.0,
            "relevance_score": 0.8,
        },
    ]

    store.store_findings(run_id, topic["id"], findings)

    sightings = store.get_sightings_for_run(topic["id"], run_id)
    assert [s["source_url"] for s in sightings] == [
        "https://reddit.com/1",
        "https://x.com/a/status/1",
    ]
    assert {s["source"] for s in sightings} == {"reddit", "x"}


def test_store_findings_records_sightings_for_resighted_findings(temp_db):
    """Test that a re-seen finding is recorded for each run that observes it."""
    topic = store.add_topic("Test Topic")
    first_run_id = store.record_run(topic["id"], source_mode="v3")
    second_run_id = store.record_run(topic["id"], source_mode="v3")
    finding = {
        "source": "reddit",
        "source_url": "https://reddit.com/1",
        "source_title": "Reddit 1",
        "content": "Content",
        "engagement_score": 10.0,
        "relevance_score": 0.7,
    }

    store.store_findings(first_run_id, topic["id"], [finding])
    store.store_findings(second_run_id, topic["id"], [{**finding, "engagement_score": 15.0}])

    first_sightings = store.get_sightings_for_run(topic["id"], first_run_id)
    second_sightings = store.get_sightings_for_run(topic["id"], second_run_id)

    assert len(first_sightings) == 1
    assert len(second_sightings) == 1
    assert first_sightings[0]["source_url"] == second_sightings[0]["source_url"]
    assert second_sightings[0]["engagement_score"] == 15.0


def test_store_findings_sightings_are_idempotent_per_run(temp_db):
    """Test that storing the same finding twice for one run does not duplicate sightings."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    finding = {
        "source": "reddit",
        "source_url": "https://reddit.com/1",
        "source_title": "Reddit 1",
        "content": "Content",
        "engagement_score": 10.0,
        "relevance_score": 0.7,
    }

    store.store_findings(run_id, topic["id"], [finding])
    store.store_findings(run_id, topic["id"], [finding])

    sightings = store.get_sightings_for_run(topic["id"], run_id)
    assert len(sightings) == 1


def test_store_findings_updates_existing_sighting_for_same_run(temp_db):
    """Test that retrying a run refreshes its sighting snapshot instead of freezing it."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    finding = {
        "source": "reddit",
        "source_url": "https://reddit.com/1",
        "source_title": "Reddit 1",
        "content": "Content",
        "engagement_score": 10.0,
        "relevance_score": 0.7,
    }

    store.store_findings(run_id, topic["id"], [finding])
    store.store_findings(
        run_id,
        topic["id"],
        [{**finding, "source_title": "Reddit 1 updated", "engagement_score": 15.0}],
    )

    sightings = store.get_sightings_for_run(topic["id"], run_id)
    assert len(sightings) == 1
    assert sightings[0]["source_title"] == "Reddit 1 updated"
    assert sightings[0]["engagement_score"] == 15.0


def test_get_latest_completed_runs_returns_newest_completed_only(temp_db):
    """Test latest-run lookup ignores failed runs and orders newest first."""
    topic = store.add_topic("Test Topic")
    old_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")
    store.record_run(topic["id"], source_mode="v3", status="failed")
    latest_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")

    runs = store.get_latest_completed_runs(topic["id"], limit=2)

    assert [run["id"] for run in runs] == [latest_run_id, old_run_id]


def test_compute_topic_delta_compares_latest_two_runs(temp_db):
    """Test watchlist delta classification using per-run sightings."""
    topic = store.add_topic("Test Topic")
    previous_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")
    store.store_findings(previous_run_id, topic["id"], [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/continued",
            "source_title": "Continued",
            "content": "Still present",
            "engagement_score": 10.0,
            "relevance_score": 0.7,
        },
        {
            "source": "x",
            "source_url": "https://x.com/dropped/status/1",
            "source_title": "Dropped",
            "content": "Dropped this run",
            "engagement_score": 20.0,
            "relevance_score": 0.8,
        },
    ])
    current_run_id = store.record_run(topic["id"], source_mode="v3", status="completed")
    store.store_findings(current_run_id, topic["id"], [
        {
            "source": "reddit",
            "source_url": "https://reddit.com/continued",
            "source_title": "Continued",
            "content": "Still present",
            "engagement_score": 15.0,
            "relevance_score": 0.7,
        },
        {
            "source": "github",
            "source_url": "https://github.com/example/new",
            "source_title": "New",
            "content": "New this run",
            "engagement_score": 30.0,
            "relevance_score": 0.9,
        },
    ])

    delta = store.compute_topic_delta(topic["id"])

    assert delta["status"] == "ok"
    assert delta["current_run_id"] == current_run_id
    assert delta["previous_run_id"] == previous_run_id
    assert delta["new"] == 1
    assert delta["continued"] == 1
    assert delta["dropped"] == 1
    assert [f["source_url"] for f in delta["findings"]["new"]] == ["https://github.com/example/new"]
    assert [f["source_url"] for f in delta["findings"]["continued"]] == ["https://reddit.com/continued"]
    assert [f["source_url"] for f in delta["findings"]["dropped"]] == ["https://x.com/dropped/status/1"]
    assert delta["sources"] == {
        "github": {"new": 1, "continued": 0, "dropped": 0},
        "reddit": {"new": 0, "continued": 1, "dropped": 0},
        "x": {"new": 0, "continued": 0, "dropped": 1},
    }


def test_compute_topic_delta_requires_two_completed_runs(temp_db):
    """Test that delta reports insufficient history before two successful runs."""
    topic = store.add_topic("Test Topic")
    store.record_run(topic["id"], source_mode="v3", status="completed")

    delta = store.compute_topic_delta(topic["id"])

    assert delta["status"] == "insufficient_history"
    assert "Need at least two completed runs" in delta["message"]


def test_update_validates_allowed_columns(temp_db, sample_report):
    """Test update_run/update_finding accept valid keys and reject invalid keys."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")

    # Valid run update key should not raise
    store.update_run(run_id, status="failed")

    findings = store.findings_from_report(sample_report)
    store.store_findings(run_id, topic["id"], findings[:1])

    conn = sqlite3.connect(str(temp_db))
    finding_id = conn.execute("SELECT id FROM findings LIMIT 1").fetchone()[0]
    conn.close()

    # Valid finding update key should not raise
    store.update_finding(finding_id, dismissed=1)

    with pytest.raises(ValueError, match="invalid_run_column"):
        store.update_run(run_id, invalid_run_column="x")

    with pytest.raises(ValueError, match="invalid_finding_column"):
        store.update_finding(finding_id, invalid_finding_column="x")

# === Tests for topic management ===


def test_add_topic(temp_db):
    """Test adding a topic."""
    topic = store.add_topic("Test Topic", schedule="0 8 * * *")
    
    assert topic["name"] == "Test Topic"
    assert topic["schedule"] == "0 8 * * *"
    assert topic["enabled"] == 1


def test_add_topic_with_search_queries(temp_db):
    """Test adding a topic with custom search queries."""
    topic = store.add_topic(
        "Test Topic",
        search_queries=["query1", "query2"],
        schedule="0 8 * * *",
    )
    
    assert topic["name"] == "Test Topic"
    assert json.loads(topic["search_queries"]) == ["query1", "query2"]


def test_persist_report_preserves_existing_watchlist_settings(temp_db, sample_report):
    import last30days as cli

    topic = store.add_topic(
        sample_report.topic,
        search_queries=["custom research query"],
        schedule="0 8 * * 1",
    )
    before = store.get_topic(sample_report.topic)

    counts = cli.persist_report(sample_report, store_db=temp_db)

    after = store.get_topic(sample_report.topic)
    assert after == before
    assert after["id"] == topic["id"]
    assert counts["new"] > 0
    assert store.get_new_findings(topic["id"])


def test_persist_report_creates_a_missing_watchlist_topic(temp_db, sample_report):
    import last30days as cli

    assert store.get_topic(sample_report.topic) is None

    counts = cli.persist_report(sample_report, store_db=temp_db)

    topic = store.get_topic(sample_report.topic)
    assert topic["schedule"] == "0 8 * * *"
    assert counts["new"] > 0


def test_add_topic_still_updates_explicit_watchlist_configuration(temp_db):
    first = store.add_topic("Configured topic", search_queries=["old"], schedule="0 8 * * 1")

    updated = store.add_topic("Configured topic", search_queries=["new"], schedule="0 9 * * 2")

    assert updated["id"] == first["id"]
    assert json.loads(updated["search_queries"]) == ["new"]
    assert updated["schedule"] == "0 9 * * 2"


def test_add_topic_normalizes_case_and_whitespace_variants(temp_db):
    """Case/whitespace variants are one watchlist topic: a duplicate add must
    not create a second enabled row (the cron would research both daily)."""
    first = store.add_topic("AI capex", search_queries=["q1"], schedule="0 8 * * 1")

    second = store.add_topic("ai capex ", search_queries=["q2"], schedule="0 9 * * 2")

    conn = sqlite3.connect(str(temp_db))
    rows = conn.execute("SELECT id, name, enabled FROM topics ORDER BY id").fetchall()
    conn.close()

    assert rows == [(first["id"], "AI capex", 1)]
    assert second["id"] == first["id"]
    assert json.loads(second["search_queries"]) == ["q2"]
    assert second["schedule"] == "0 9 * * 2"
    assert store.get_topic("AI CAPEX")["id"] == first["id"]
    assert store.remove_topic("ai capex ") is True
    assert store.get_topic("AI capex") is None


def test_add_topic_preserves_meaningful_punctuation(temp_db):
    cpp = store.add_topic("C++", search_queries=["templates"], schedule="0 8 * * 1")
    csharp = store.add_topic("C#", search_queries=["dotnet"], schedule="0 9 * * 2")

    assert cpp["id"] != csharp["id"]
    assert store.add_topic(" c++ ", update_existing=False)["id"] == cpp["id"]
    assert store.add_topic(" c# ", update_existing=False)["id"] == csharp["id"]
    for alias, topic, queries, schedule in [
        (" c++ ", cpp, ["templates"], "0 8 * * 1"),
        (" c# ", csharp, ["dotnet"], "0 9 * * 2"),
    ]:
        stored = store.get_topic(alias)
        assert stored["id"] == topic["id"]
        assert json.loads(stored["search_queries"]) == queries
        assert stored["schedule"] == schedule


def test_remove_topic_cascades_findings(temp_db, sample_report):
    """Test that removing a topic deletes its findings and runs."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    findings = store.findings_from_report(sample_report)
    store.store_findings(run_id, topic["id"], findings)
    
    # Verify data exists
    conn = sqlite3.connect(str(temp_db))
    finding_count = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
    run_count = conn.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0]
    assert finding_count == 4
    assert run_count == 1
    conn.close()
    
    # Remove topic
    removed = store.remove_topic("Test Topic")
    assert removed is True
    
    # Verify cascade delete
    conn = sqlite3.connect(str(temp_db))
    finding_count = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
    run_count = conn.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0]
    assert finding_count == 0
    assert run_count == 0
    conn.close()


def test_removed_run_usage_preserves_utc_day(temp_db):
    topic = store.add_topic("Recorded topic")
    with sqlite3.connect(temp_db) as conn:
        conn.executemany(
            "INSERT INTO research_runs (topic_id, run_date, token_cost, cost_unknown) VALUES (?, ?, ?, ?)",
            [
                (topic["id"], "2025-03-05 23:59:59", 0.5, 1),
                (topic["id"], "2025-03-06 00:00:00", 1.25, 0),
            ],
        )
    assert store.remove_topic("Recorded topic")
    assert store.get_daily_usage("2025-03-05") == (0.5, 1)
    assert store.get_daily_usage("2025-03-06") == (1.25, 0)
    assert store.get_daily_usage("2025-03-07") == (0, 0)


def test_list_topics(temp_db):
    """Test listing topics with stats."""
    # Add multiple topics
    store.add_topic("Topic 1")
    store.add_topic("Topic 2")
    store.add_topic("Topic 3")
    
    topics = store.list_topics()
    
    assert len(topics) == 3
    assert {t["name"] for t in topics} == {"Topic 1", "Topic 2", "Topic 3"}
    
    # Check that stats fields are present
    for topic in topics:
        assert "finding_count" in topic
        assert "last_run" in topic
        assert "last_status" in topic

# === Tests for get_new_findings() ===


def test_get_new_findings(temp_db, sample_report):
    """Test retrieving new findings for a topic."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    findings = store.findings_from_report(sample_report)
    store.store_findings(run_id, topic["id"], findings)
    
    new_findings = store.get_new_findings(topic["id"])
    
    assert len(new_findings) == 4
    sources = {f["source"] for f in new_findings}
    assert "hackernews" in sources
    assert "polymarket" in sources


def test_get_new_findings_filters_by_date(temp_db, sample_report):
    """Test that since parameter filters findings correctly."""
    topic = store.add_topic("Test Topic")
    run_id = store.record_run(topic["id"], source_mode="v3")
    findings = store.findings_from_report(sample_report)
    store.store_findings(run_id, topic["id"], findings)
    
    # Use UTC because store writes first_seen via SQLite's datetime('now') (UTC).
    # Local-time math here would flake near midnight UTC.
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    new_findings = store.get_new_findings(topic["id"], since=tomorrow)

    assert len(new_findings) == 0

    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    new_findings = store.get_new_findings(topic["id"], since=yesterday)

    assert len(new_findings) == 4

# === Tests for the discovery topic queue (migration 3, U6) ===


def test_init_db_reaches_migration_8_with_discovery_topics_table(temp_db):
    """A fresh database reaches migration 8 with the queue table present."""
    conn = sqlite3.connect(str(temp_db))
    version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='discovery_topics'"
    ).fetchone()
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(discovery_topics)").fetchall()
    }
    conn.close()

    assert version == 8
    assert table is not None
    assert {
        "id", "name", "normalized_name", "entity_key", "domain",
        "first_surfaced", "last_surfaced", "surface_count", "status",
        "covered_at", "last_run_ref",
    } <= columns


def test_migration_2_db_upgrades_to_8_without_data_loss(tmp_path, monkeypatch):
    """A database built at migration 2 gains the queue table without losing rows."""
    db_path = tmp_path / "research.db"
    monkeypatch.setattr(store, "_db_override", db_path)
    full_migrations = store.MIGRATIONS

    monkeypatch.setattr(store, "MIGRATIONS", {2: full_migrations[2]})
    store.init_db()
    # Raw insert because this schema has no normalized_name column yet.
    with sqlite3.connect(db_path) as conn:
        topic_id = conn.execute(
            "INSERT INTO topics (name) VALUES ('Preexisting Topic')"
        ).lastrowid
        run_id = conn.execute(
            "INSERT INTO research_runs (topic_id, run_date, source_mode) VALUES (?, datetime('now'), 'v3')",
            (topic_id,),
        ).lastrowid
        finding_id = conn.execute(
            """INSERT INTO findings (run_id, topic_id, source, source_url, source_title, content)
               VALUES (?, ?, 'reddit', 'https://reddit.com/preexisting', 'Preexisting', 'Content')""",
            (run_id, topic_id),
        ).lastrowid
        conn.execute(
            """INSERT INTO finding_sightings (finding_id, run_id, topic_id, source, source_url)
               SELECT id, run_id, topic_id, source, source_url FROM findings"""
        )

    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 2
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='discovery_topics'"
    ).fetchone() is None
    conn.close()

    monkeypatch.setattr(store, "MIGRATIONS", full_migrations)
    store.init_db()

    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='discovery_topics'"
    ).fetchone() is not None
    assert conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert store.search_findings("Preexisting")[0]["source_url"] == "https://reddit.com/preexisting"
    assert store.get_sightings_for_run(topic_id, run_id)[0]["finding_id"] == finding_id
    assert store.store_findings(store.record_run(topic_id), topic_id, [{
        "source": "reddit", "source_url": "https://reddit.com/preexisting",
    }]) == {"new": 0, "updated": 1}
    conn.close()


def test_cost_migration_preserves_known_spend_and_marks_legacy_zero_unknown(tmp_path, monkeypatch):
    db_path = tmp_path / "research.db"
    monkeypatch.setattr(store, "_db_override", db_path)
    full_migrations = store.MIGRATIONS
    monkeypatch.setattr(store, "MIGRATIONS", {key: value for key, value in full_migrations.items() if key < 4})
    store.init_db()
    # Raw insert because this schema has no normalized_name column yet.
    conn = sqlite3.connect(db_path)
    try:
        topic_id = conn.execute("INSERT INTO topics (name) VALUES ('Legacy')").lastrowid
        conn.executemany(
            "INSERT INTO research_runs (topic_id, run_date, token_cost) VALUES (?, datetime('now'), ?)",
            [(topic_id, 0), (topic_id, 1.25)],
        )
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr(store, "MIGRATIONS", full_migrations)
    store.init_db()
    store.init_db()
    assert store.get_daily_cost() == 1.25
    assert store.get_daily_usage()[1] == 1
    assert store.remove_topic("Legacy")
    assert store.get_latest_completed_runs(topic_id) == []
    assert store.get_daily_cost() == 1.25
    assert store.get_daily_usage()[1] == 1


def test_migration_backfills_topic_normalized_name_and_disables_duplicates(tmp_path, monkeypatch):
    """Upgrading a v6 DB keys topics on the normalized name: the oldest
    case-variant stays active, later duplicates are disabled in place with
    rows and original names preserved."""
    db_path = tmp_path / "research.db"
    monkeypatch.setattr(store, "_db_override", db_path)
    full_migrations = store.MIGRATIONS

    monkeypatch.setattr(store, "MIGRATIONS", {
        key: value for key, value in full_migrations.items() if key <= 6
    })
    store.init_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO topics (id, name) VALUES (1, 'AI capex')")
        conn.execute("INSERT INTO topics (id, name) VALUES (2, 'ai capex ')")

    monkeypatch.setattr(store, "MIGRATIONS", full_migrations)
    store.init_db()

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT id, name, normalized_name, enabled FROM topics ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows == [
        (1, "AI capex", "ai capex", 1),
        (2, "ai capex ", None, 0),
    ]
    assert store.get_topic("AI CAPEX")["id"] == 1


def _seed_v6_duplicate_topics(tmp_path, monkeypatch):
    """Build a v6-schema DB with two case-variant topic rows, then run the full
    migration: row 1 stays active under the normalized key, row 2 becomes a
    disabled husk with normalized_name NULL."""
    db_path = tmp_path / "research.db"
    monkeypatch.setattr(store, "_db_override", db_path)
    full_migrations = store.MIGRATIONS
    monkeypatch.setattr(store, "MIGRATIONS", {
        key: value for key, value in full_migrations.items() if key <= 6
    })
    store.init_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO topics (id, name) VALUES (1, 'AI capex')")
        conn.execute("INSERT INTO topics (id, name) VALUES (2, 'ai capex ')")
    monkeypatch.setattr(store, "MIGRATIONS", full_migrations)
    store.init_db()
    return db_path


def test_add_topic_adopts_disabled_husk_left_by_migration(tmp_path, monkeypatch):
    """Re-adding a topic by the exact raw string of the disabled husk the
    migration left behind (after removing the active row) must not raise:
    the husk is adopted in place instead of INSERTing into UNIQUE(name)."""
    db_path = _seed_v6_duplicate_topics(tmp_path, monkeypatch)
    assert store.remove_topic("AI capex") is True

    added = store.add_topic("ai capex ", search_queries=["q"], schedule="0 9 * * 2")

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT id, name, normalized_name, enabled FROM topics ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows == [(2, "ai capex ", "ai capex", 1)]
    assert added["id"] == 2
    assert json.loads(added["search_queries"]) == ["q"]
    assert added["schedule"] == "0 9 * * 2"
    assert store.get_topic("AI CAPEX")["id"] == 2


def test_remove_topic_by_exact_legacy_name_preserves_active_history(tmp_path, monkeypatch):
    _seed_v6_duplicate_topics(tmp_path, monkeypatch)
    run_id = store.record_run(1)

    assert store.remove_topic("ai capex ")

    assert [row["id"] for row in store.list_topics()] == [1]
    assert store.get_latest_completed_runs(1)[0]["id"] == run_id
    assert store.remove_topic("AI CAPEX")
    assert store.list_topics() == []


@pytest.mark.parametrize("already_upgraded", [False, True])
@pytest.mark.parametrize("command", ["query", "delta"])
def test_history_commands_prefer_exact_legacy_topic(tmp_path, monkeypatch, capsys, already_upgraded, command):
    import watchlist

    active_name = "Grid batteries"
    legacy_name = "grid batteries "
    monkeypatch.setattr(store, "_db_override", tmp_path / "research.db")
    with monkeypatch.context() as v6:
        v6.setattr(store, "MIGRATIONS", {
            key: value for key, value in store.MIGRATIONS.items() if key <= 6
        })
        store.init_db()
        with closing(store._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO topics (id, name) VALUES (?, ?)",
                [(1, active_name), (2, legacy_name)],
            )
        for topic_id in (1, 2):
            for sequence in ("previous", "current"):
                run_id = store.record_run(topic_id)
                store.store_findings(run_id, topic_id, [{
                    "source": "reddit",
                    "source_url": f"https://example.test/{topic_id}/{sequence}",
                }])
    if already_upgraded:
        store.init_db()

    module = store if command == "query" else watchlist
    for name, expected_name, topic_id in [
        (legacy_name, legacy_name, 2),
        ("GRID BATTERIES", active_name, 1),
    ]:
        monkeypatch.setattr(sys, "argv", [f"{module.__name__}.py", command, name])
        module.main()
        output = json.loads(capsys.readouterr().out)
        assert output["topic"] == expected_name
        findings = output["findings"] if command == "query" else output["findings"]["new"]
        expected_urls = {f"https://example.test/{topic_id}/current"}
        if command == "query":
            expected_urls.add(f"https://example.test/{topic_id}/previous")
        assert {row["source_url"] for row in findings} == expected_urls

    assert store.get_topic(legacy_name)["id"] == 1
    assert [(row["id"], row["enabled"]) for row in store.list_topics()] == [(1, 1), (2, 0)]


def test_add_topic_locks_legacy_adoption_against_concurrent_insert(tmp_path, monkeypatch):
    db_path = _seed_v6_duplicate_topics(tmp_path, monkeypatch)
    assert store.remove_topic("AI capex")
    connect = store._connect
    competing_errors = []

    class ContestedConnection:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def execute(self, sql, params=()):
            cursor = self.conn.execute(sql, params)
            if "AND NOT EXISTS (SELECT 1 FROM topics WHERE normalized_name" not in sql:
                return cursor
            row = cursor.fetchone()
            # Attempt the competing write as soon as the legacy-row lookup finishes.
            with closing(sqlite3.connect(db_path, timeout=0)) as other, other:
                try:
                    other.execute(
                        "INSERT INTO topics (name, normalized_name) VALUES (?, ?)",
                        ("AI CAPEX", "ai capex"),
                    )
                except sqlite3.OperationalError as exc:
                    competing_errors.append(exc.sqlite_errorcode)
            return SimpleNamespace(fetchone=lambda: row)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", lambda *a, **kw: ContestedConnection(connect(*a, **kw)))
        adopted = store.add_topic("ai capex ")

    assert competing_errors == [sqlite3.SQLITE_BUSY]
    assert adopted["id"] == 2
    assert store.add_topic("AI CAPEX")["id"] == 2
    assert [row["id"] for row in store.list_topics()] == [2]


def test_add_topic_exact_husk_string_updates_canonical_row(tmp_path, monkeypatch):
    """Re-adding the husk's exact string while the canonical row still owns the
    normalized key must update that canonical row — not crash on UNIQUE(name)
    and not resurrect the disabled husk as a second row."""
    db_path = _seed_v6_duplicate_topics(tmp_path, monkeypatch)

    added = store.add_topic("ai capex ", search_queries=["q"], schedule="0 9 * * 2")

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT id, name, normalized_name, enabled FROM topics ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows == [
        (1, "AI capex", "ai capex", 1),
        (2, "ai capex ", None, 0),
    ]
    assert added["id"] == 1
    assert json.loads(added["search_queries"]) == ["q"]
    assert added["schedule"] == "0 9 * * 2"


def test_add_topic_all_punctuation_names_stay_distinct(temp_db):
    """Names that normalize to nothing have no identity key (the same rule the
    backfill applies): they keep normalized_name NULL and act as exact-string
    topics instead of colliding on the empty normalized key."""
    bangs = store.add_topic("!!!", search_queries=["q1"])
    marks = store.add_topic("???", search_queries=["q2"])

    conn = sqlite3.connect(str(temp_db))
    rows = conn.execute(
        "SELECT id, name, normalized_name FROM topics ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows == [(bangs["id"], "!!!", None), (marks["id"], "???", None)]
    assert store.get_topic("!!!")["id"] == bangs["id"]
    assert store.get_topic("???")["id"] == marks["id"]

    again = store.add_topic("!!!", search_queries=["q3"], schedule="0 9 * * 2")
    assert again["id"] == bangs["id"]
    assert json.loads(again["search_queries"]) == ["q3"]
    assert len(store.list_topics()) == 2
    assert store.remove_topic("!!!") is True
    assert store.get_topic("???")["id"] == marks["id"]


def test_record_discovery_surfacing_inserts_fresh_row(temp_db):
    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates",
        domain="AI agents",
        run_ref="discover:AI agents:2026-07-20T00:00:00+00:00",
        as_of="2026-07-20",
    )

    assert row["name"] == "Gemma 4 chat templates"
    assert row["normalized_name"] == "gemma 4 chat templates"
    assert row["domain"] == "AI agents"
    assert row["surface_count"] == 1
    assert row["first_surfaced"] == "2026-07-20"
    assert row["last_surfaced"] == "2026-07-20"
    assert row["status"] == "surfaced"
    assert row["covered_at"] is None
    assert row["entity_key"]  # computed at write time from entity tokens


def test_record_discovery_surfacing_resurfacing_increments_count(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    # Same normalized identity: casefold, punctuation-stripped, whitespace-collapsed.
    row = store.record_discovery_surfacing(
        "  GEMMA 4  chat, templates! ", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
    )

    assert row["surface_count"] == 2
    assert row["first_surfaced"] == "2026-07-13"
    assert row["last_surfaced"] == "2026-07-20"
    assert row["last_run_ref"] == "run-2"

    conn = sqlite3.connect(str(temp_db))
    assert conn.execute("SELECT COUNT(*) FROM discovery_topics").fetchone()[0] == 1
    conn.close()


def test_record_discovery_surfacing_blank_domain_resurfacing_preserves_prior_domain(temp_db):
    """A bare global-trending resurfacing (domain='') must not blank a domain
    recorded by an earlier, domain-scoped surfacing of the same topic."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="", run_ref="run-2", as_of="2026-07-20",
    )

    assert row["domain"] == "AI agents"
    assert row["surface_count"] == 2


def test_record_discovery_surfacing_none_domain_resurfacing_preserves_prior_domain(temp_db):
    """If the API is called with domain=None (bypassing the str default),
    that must not bind NULL and blank a previously recorded domain either."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain=None, run_ref="run-2", as_of="2026-07-20",
    )

    assert row["domain"] == "AI agents"
    assert row["surface_count"] == 2


def test_record_discovery_surfacing_new_nonempty_domain_still_updates(temp_db):
    """A resurfacing that supplies a NEW non-empty domain should still update
    the stored domain - only a blank/None incoming domain preserves history."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="LLM tooling", run_ref="run-2", as_of="2026-07-20",
    )

    assert row["domain"] == "LLM tooling"
    assert row["surface_count"] == 2


def test_match_discovery_topic_exact_normalized_name(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-20",
    )

    match = store.match_discovery_topic("gemma 4 CHAT templates!")

    assert match is not None
    assert match["normalized_name"] == "gemma 4 chat templates"


def test_match_discovery_topic_cross_matches_near_duplicates_without_merging(temp_db):
    """Two angles on the same subject cross-match for annotation, but recording
    both keeps both rows - matching NEVER merges."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    match = store.match_discovery_topic("Gemma 4 tool calling fixes")
    assert match is not None
    assert match["normalized_name"] == "gemma 4 chat templates"

    store.record_discovery_surfacing(
        "Gemma 4 tool calling fixes", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
    )

    conn = sqlite3.connect(str(temp_db))
    rows = conn.execute(
        "SELECT normalized_name, surface_count FROM discovery_topics ORDER BY id"
    ).fetchall()
    conn.close()
    assert rows == [
        ("gemma 4 chat templates", 1),
        ("gemma 4 tool calling fixes", 1),
    ]


def test_match_discovery_topic_unrelated_names_do_not_match(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-20",
    )

    assert store.match_discovery_topic("OpenAI Agent SDK pricing") is None
    assert store.match_discovery_topic("Rust async runtime debates") is None


def test_match_discovery_topic_empty_queue_returns_none(temp_db):
    assert store.match_discovery_topic("Anything at all") is None


def test_record_discovery_surfacing_inherit_covered_creates_row_born_covered(temp_db):
    """A fresh row recorded with inherit_covered_at is born covered - the
    caller passes it when the name fuzzy-matched an already-covered prior,
    so a user's covered mark survives judge naming drift (review #7)."""
    row = store.record_discovery_surfacing(
        "Gemma 4 template fixes", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
        inherit_covered_at="2026-07-14",
    )

    assert row["status"] == "covered"
    assert row["covered_at"] == "2026-07-14"
    assert row["surface_count"] == 1


def test_record_discovery_surfacing_inherit_never_alters_existing_row_status(temp_db):
    """The ON CONFLICT path ignores inherit_covered_at: an existing surfaced
    row stays surfaced, and an existing covered row stays covered with its
    original covered_at."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
        inherit_covered_at="2026-07-14",
    )
    assert row["status"] == "surfaced"
    assert row["covered_at"] is None

    store.mark_discovery_covered("Gemma 4 chat templates", as_of="2026-07-21")
    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-3", as_of="2026-07-22",
        inherit_covered_at=None,
    )
    assert row["status"] == "covered"
    assert row["covered_at"] == "2026-07-21"


def test_covered_status_survives_judge_rename_across_runs(temp_db):
    """Flip-flop regression (review #7): cover name A; a fuzzy-matching
    rename B is recorded born-covered; resurfacing B exact-matches its own
    covered row, so the covered mark never silently evaporates."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    store.mark_discovery_covered("Gemma 4 chat templates", as_of="2026-07-14")

    prior = store.match_discovery_topic("Gemma 4 template fixes")
    assert prior is not None and prior["status"] == "covered"
    store.record_discovery_surfacing(
        "Gemma 4 template fixes", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
        inherit_covered_at=prior["covered_at"],
    )

    exact = store.match_discovery_topic("Gemma 4 template fixes")
    assert exact is not None
    assert exact["status"] == "covered"
    assert exact["covered_at"] == "2026-07-14"


def test_record_discovery_surfacing_same_run_ref_is_idempotent(temp_db):
    """AE6: a retry within the same run identity (e.g. --finalize re-run with
    a corrected angles file) never double-counts - the guarded call returns
    the row unchanged."""
    first = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    retry = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-20",
    )

    assert retry["surface_count"] == 1
    assert retry["last_surfaced"] == "2026-07-13"
    assert retry == first


def test_record_discovery_surfacing_same_run_ref_is_idempotent_concurrently(temp_db, monkeypatch):
    real_connect = store._connect
    barrier = threading.Barrier(2)

    class CoordinatedConnection:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            if sql.strip() == "BEGIN IMMEDIATE":
                barrier.wait(timeout=5)
            return self._conn.execute(sql, params)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self._conn.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(store, "init_db", lambda: None)
    monkeypatch.setattr(
        store,
        "_connect",
        lambda *args, **kwargs: CoordinatedConnection(real_connect(*args, **kwargs)),
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                store.record_discovery_surfacing,
                "Gemma 4 chat templates",
                domain="AI agents",
                run_ref="run-1",
                as_of="2026-11-30",
            )
            for _ in range(2)
        ]
        rows = [future.result(timeout=10) for future in futures]

    assert [row["surface_count"] for row in rows] == [1, 1]
    conn = sqlite3.connect(str(temp_db))
    try:
        count = conn.execute(
            "SELECT surface_count FROM discovery_topics WHERE normalized_name = ?",
            (store._normalize_discovery_name("Gemma 4 chat templates"),),
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_record_discovery_surfacing_guard_is_per_run_not_global(temp_db):
    """A later run with a DIFFERENT run_ref still increments: the idempotency
    guard binds to one run identity, never to the row."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-2", as_of="2026-07-20",
    )

    assert row["surface_count"] == 2
    assert row["last_surfaced"] == "2026-07-20"
    assert row["last_run_ref"] == "run-2"


def test_discovery_run_replays_fuzzy_prior_after_another_run(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI", run_ref="seed", as_of="2026-07-13",
    )
    store.mark_discovery_covered("Gemma 4 chat templates", as_of="2026-07-14")
    names = ["Gemma 4 template fixes", "Gemma 4 enterprise"]
    first = store.record_discovery_run(names, domain="AI", run_ref="A", as_of="2026-07-20")
    assert all(prior["surface_count"] == 1 and prior["status"] == "covered" for prior in first)
    second = store.record_discovery_run(names, domain="ML", run_ref="B", as_of="2026-07-21")
    assert all(prior["surface_count"] == 1 for prior in second)
    assert store.record_discovery_run(names, domain="AI", run_ref="A", as_of="2026-07-20") == first
    for name in names:
        row = store.match_discovery_topic(name)
        assert row["surface_count"] == 2
        assert row["last_run_ref"] == "B"
        assert row["covered_at"] == "2026-07-14"


def test_discovery_run_receipts_roll_back_with_queue_rows(temp_db, monkeypatch):
    original = store._record_discovery_surfacing
    def fail_second(conn, name, *args):
        if name == "Second":
            raise sqlite3.OperationalError("interrupted before second topic")
        return original(conn, name, *args)

    names = ["First", "Second"]
    with monkeypatch.context() as patch:
        patch.setattr(store, "_record_discovery_surfacing", fail_second)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            store.record_discovery_run(names, domain="AI", run_ref="A", as_of="2026-07-20")
    assert store.list_discovery_queue() == []
    conn = store._connect()
    try:
        assert conn.execute("SELECT count(*) FROM discovery_run_receipts").fetchone()[0] == 0
    finally:
        conn.close()

    assert store.record_discovery_run(names, domain="AI", run_ref="A", as_of="2026-07-20") == [None, None]
    assert [row["surface_count"] for row in store.list_discovery_queue()] == [1, 1]


def test_record_discovery_surfacing_nonconsecutive_retry_is_idempotent(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI", run_ref="A", as_of="2026-07-13",
    )
    second = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="ML", run_ref="B", as_of="2026-07-20",
    )
    retried = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI", run_ref="A", as_of="2026-07-13",
    )
    assert retried == second
    assert retried["surface_count"] == 2


def test_record_discovery_surfacing_same_run_ref_never_touches_covered(temp_db):
    """The guard obeys the existing never-mutate rule: a retry against a
    covered row leaves status/covered_at exactly as the user set them."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )
    store.mark_discovery_covered("Gemma 4 chat templates", as_of="2026-07-14")

    retry = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-20",
        inherit_covered_at="2026-07-19",
    )

    assert retry["surface_count"] == 1
    assert retry["status"] == "covered"
    assert retry["covered_at"] == "2026-07-14"


def test_record_discovery_surfacing_blank_run_ref_keeps_legacy_increment(temp_db):
    """Callers that pass no run_ref (blank) keep the pre-guard behavior:
    every surfacing increments. The guard only binds real run identities."""
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", as_of="2026-07-13",
    )
    row = store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", as_of="2026-07-20",
    )

    assert row["surface_count"] == 2


def test_mark_discovery_covered_by_exact_name(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    row = store.mark_discovery_covered("Gemma 4 chat templates", as_of="2026-07-20")

    assert row is not None
    assert row["status"] == "covered"
    assert row["covered_at"] == "2026-07-20"


def test_mark_discovery_covered_unknown_name_returns_none(temp_db):
    store.record_discovery_surfacing(
        "Gemma 4 chat templates", domain="AI agents", run_ref="run-1", as_of="2026-07-13",
    )

    # Exact normalized match required: a near-duplicate must NOT cover the row.
    assert store.mark_discovery_covered("Gemma 4 tool calling fixes", as_of="2026-07-20") is None
    assert store.mark_discovery_covered("No Such Topic", as_of="2026-07-20") is None


def test_list_discovery_queue_orders_by_last_surfaced_and_filters_status(temp_db):
    store.record_discovery_surfacing("Older topic", domain="d", run_ref="r1", as_of="2026-07-01")
    store.record_discovery_surfacing("Newer topic", domain="d", run_ref="r2", as_of="2026-07-19")
    store.record_discovery_surfacing("Covered topic", domain="d", run_ref="r3", as_of="2026-07-10")
    store.mark_discovery_covered("Covered topic", as_of="2026-07-20")

    all_rows = store.list_discovery_queue()
    assert [r["name"] for r in all_rows] == ["Newer topic", "Covered topic", "Older topic"]

    surfaced = store.list_discovery_queue(status="surfaced")
    assert [r["name"] for r in surfaced] == ["Newer topic", "Older topic"]

    covered = store.list_discovery_queue(status="covered")
    assert [r["name"] for r in covered] == ["Covered topic"]


def test_store_findings_none_engagement_on_update_does_not_crash(temp_db):
    """Regression: store_findings must not TypeError when an update-path finding
    carries engagement_score=None.

    .get("engagement_score", 0) only substitutes 0 for an *absent* key, so a
    present-but-None value reached max(None, existing) on the update branch.
    store_findings accepts arbitrary List[Dict[str, Any]] callers, so the
    boundary must stay null-safe (engagement_score is float | None in schema.py).
    """
    topic_id = store.add_topic("None Engagement Topic")["id"]
    url = "https://example.com/none-engagement"
    base = {
        "source": "reddit",
        "source_url": url,
        "source_title": "T",
        "author": "",
        "content": "",
        "summary": "",
        "relevance_score": 0.5,
    }

    # First sighting carries a real engagement score.
    run1 = store.record_run(topic_id, source_mode="test", status="running")
    store.store_findings(run1, topic_id, [{**base, "engagement_score": 5.0}])

    # Re-sighting the same URL with engagement_score=None takes the UPDATE branch;
    # before the fix this raised TypeError from max(None, 5.0).
    run2 = store.record_run(topic_id, source_mode="test", status="running")
    counts = store.store_findings(run2, topic_id, [{**base, "engagement_score": None}])
    assert counts["updated"] == 1

    con = sqlite3.connect(str(temp_db))
    try:
        stored = con.execute(
            "SELECT engagement_score FROM findings WHERE source_url = ?", (url,)
        ).fetchone()[0]
    finally:
        con.close()
    # max(None -> 0, existing 5.0) keeps the higher real score.
    assert stored == 5.0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_scoped_db_routes_all_store_access_and_restores(tmp_path):
    scoped = tmp_path / "client" / "research.db"
    scoped.parent.mkdir()
    before = store._db_override

    with store.scoped_db(scoped):
        assert store._get_db_path() == scoped
        store.init_db()

    assert store._db_override == before
    assert scoped.is_file()


def test_scoped_db_with_none_is_a_no_op(tmp_path):
    before = store._db_override
    with store.scoped_db(None):
        assert store._get_db_path() == (before or store.DB_PATH)
    assert store._db_override == before


def test_persist_report_with_scoped_store_writes_inside_save_dir(tmp_path, sample_report):
    import last30days as cli

    shared = tmp_path / "shared.db"
    scoped = tmp_path / "client" / "research.db"
    scoped.parent.mkdir()
    original_override = store._db_override
    store._db_override = shared
    try:
        store.init_db()
        counts = cli.persist_report(sample_report, store_db=scoped)
    finally:
        store._db_override = original_override

    assert counts["new"] > 0
    assert scoped.is_file()
    with sqlite3.connect(scoped) as conn:
        assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] > 0
    # The shared store saw no findings from the scoped run.
    with sqlite3.connect(shared) as conn:
        assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 0


@pytest.mark.parametrize("value", ["7dd", "-1d", "d", "7", "1w", "7D", ""])
def test_store_query_since_rejects_malformed_durations(value, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["store.py", "query", "Test", f"--since={value}"])
    monkeypatch.setattr(
        store, "init_db", lambda: pytest.fail("malformed --since reached database setup")
    )

    with pytest.raises(SystemExit) as exc_info:
        store.main()

    assert exc_info.value.code == 2
    assert "non-negative integer duration" in capsys.readouterr().err


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("1000000000d", id="timedelta-overflow"),
        pytest.param("10000000d", id="datetime-underflow"),
    ],
)
def test_store_query_since_rejects_out_of_range_durations(value, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["store.py", "query", "Test", f"--since={value}"])
    monkeypatch.setattr(
        store, "init_db", lambda: pytest.fail("out-of-range --since reached database setup")
    )

    with pytest.raises(SystemExit) as exc_info:
        store.main()

    assert exc_info.value.code == 2
    assert "argument --since: duration is out of range" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0d", "2026-11-30"), ("7d", "2026-11-23"), ("30d", "2026-10-31")],
)
def test_store_query_since_accepts_non_negative_day_durations(
    value, expected, monkeypatch
):
    class FixedDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 11, 30, tzinfo=timezone.utc)

    seen = []
    monkeypatch.setattr(store, "datetime", FixedDateTime)
    monkeypatch.setattr(store, "init_db", lambda: None)

    def get_history_topic(name, *, prefer_exact):
        assert prefer_exact
        return {"id": 1, "name": name}

    monkeypatch.setattr(store, "get_topic", get_history_topic)
    monkeypatch.setattr(
        store, "get_new_findings", lambda topic_id, since: seen.append(since) or []
    )
    monkeypatch.setattr(sys, "argv", ["store.py", "query", "Test", f"--since={value}"])

    store.main()

    assert seen == [expected]


def test_scoped_db_creates_directory_ending_in_a_space(tmp_path):
    save_dir = tmp_path / "client dir "

    with store.scoped_db(save_dir / "research.db"):
        store.init_db()
        store.add_topic("Space Topic")

    assert (save_dir.resolve() / "research.db").is_file()
