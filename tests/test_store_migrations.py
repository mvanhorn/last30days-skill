"""Migrations publish schema changes and their version marker together."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import store


@pytest.fixture
def legacy_store(tmp_path, monkeypatch, request):
    path = tmp_path / "research.db"
    version = getattr(request, "param", 3)
    monkeypatch.setattr(store, "_db_override", path)
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "MIGRATIONS", {
            key: value for key, value in store.MIGRATIONS.items() if key <= version
        })
        store.init_db()
    return path, version


@pytest.mark.parametrize("legacy_store", [7], indirect=True)
def test_failed_normalized_name_migration_rolls_back_and_retry_succeeds(legacy_store):
    conn = store._connect()

    def deny_version_write(action, table, *unused):
        return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and table == "schema_version" else sqlite3.SQLITE_OK

    conn.set_authorizer(deny_version_write)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="authorized"):
            store._run_migrations(conn)
    finally:
        conn.close()

    conn = store._connect()
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 7
        assert "normalized_name" not in {row[1] for row in conn.execute("PRAGMA table_info(topics)")}
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_topics_normalized_name'"
        ).fetchone() is None
    finally:
        conn.close()

    store.init_db()
    conn = store._connect()
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
        assert "normalized_name" in {row[1] for row in conn.execute("PRAGMA table_info(topics)")}
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_topics_normalized_name'"
        ).fetchone() is not None
    finally:
        conn.close()


@pytest.mark.parametrize("legacy_store", [6], indirect=True)
def test_topic_name_migration_preserves_the_enabled_schedule(legacy_store):
    conn = store._connect()
    try:
        with conn:
            conn.executemany(
                "INSERT INTO topics (name, enabled, search_queries, schedule) VALUES (?, ?, ?, ?)",
                [
                    ("AI capex", 0, '["old query"]', "0 8 * * *"),
                    ("ai capex ", 1, '["live query"]', "0 9 * * 1"),
                ],
            )
    finally:
        conn.close()

    store.init_db()

    live = store.get_topic("AI CAPEX")
    assert live["name"] == "ai capex "
    assert live["enabled"] == 1
    assert live["search_queries"] == '["live query"]'
    assert live["schedule"] == "0 9 * * 1"
    assert [(row["name"], row["enabled"]) for row in store.list_topics()] == [
        ("AI capex", 0),
        ("ai capex ", 1),
    ]


@pytest.mark.parametrize("legacy_store", [6], indirect=True)
def test_topic_name_migration_preserves_meaningful_punctuation(legacy_store):
    conn = store._connect()
    try:
        with conn:
            conn.executemany(
                "INSERT INTO topics (name, schedule) VALUES (?, ?)",
                [("C++", "0 8 * * 1"), ("C#", "0 9 * * 2"), (" c++ ", "0 8 * * *")],
            )
    finally:
        conn.close()

    store.init_db()

    assert {
        (row["name"], row["normalized_name"], row["enabled"], row["schedule"])
        for row in store.list_topics()
    } == {
        ("C++", "c++", 1, "0 8 * * 1"),
        ("C#", "c#", 1, "0 9 * * 2"),
        (" c++ ", None, 0, "0 8 * * *"),
    }


@pytest.mark.parametrize("legacy_store", [7], indirect=True)
def test_watchlist_migration_preserves_v7_discovery_receipts(legacy_store, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "MIGRATIONS", {
            version: sql for version, sql in store.MIGRATIONS.items() if version <= 7
        })
        first = store.record_discovery_run(
            ["Gemma 4"], domain="AI", run_ref="first", as_of="2026-07-10"
        )
        store.record_discovery_run(
            ["Gemma 4"], domain="AI", run_ref="second", as_of="2026-07-11"
        )
        conn = store._connect()
        try:
            with conn:
                conn.execute("INSERT INTO topics (name) VALUES ('C++')")
        finally:
            conn.close()

    store.init_db()

    assert store.get_topic(" c++ ")["name"] == "C++"
    assert store.record_discovery_run(
        ["Gemma 4"], domain="AI", run_ref="first", as_of="2026-07-10"
    ) == first == [None]
    assert store.match_discovery_topic("Gemma 4")["surface_count"] == 2


@pytest.mark.parametrize("legacy_store", [3, 4], indirect=True)
def test_failed_version_write_rolls_back_schema_and_retry_succeeds(legacy_store):
    _, previous_version = legacy_store
    conn = store._connect()

    def deny_version_write(action, table, *unused):
        return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and table == "schema_version" else sqlite3.SQLITE_OK

    conn.set_authorizer(deny_version_write)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="authorized"):
            store._run_migrations(conn)
    finally:
        conn.close()

    conn = store._connect()
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == previous_version
        columns = {row[1] for row in conn.execute("PRAGMA table_info(research_runs)")}
        assert ("cost_unknown" in columns) == (previous_version == 4)
        assert conn.execute("PRAGMA table_info(removed_run_usage)").fetchall() == []
    finally:
        conn.close()
    store.init_db()
    conn = store._connect()
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
        assert "cost_unknown" in {row[1] for row in conn.execute("PRAGMA table_info(research_runs)")}
        assert {row[1] for row in conn.execute("PRAGMA table_info(removed_run_usage)")} == {
            "run_id", "run_day", "token_cost", "cost_unknown",
        }
    finally:
        conn.close()


@pytest.mark.parametrize("legacy_store", [5], indirect=True)
def test_event_identity_upgrade_rolls_back_with_existing_findings(legacy_store):
    conn = store._connect()
    try:
        topic_id = conn.execute("INSERT INTO topics (name) VALUES ('FX')").lastrowid
        run_id = conn.execute(
            "INSERT INTO research_runs (topic_id, run_date) VALUES (?, datetime('now'))", (topic_id,),
        ).lastrowid
        conn.execute(
            """INSERT INTO findings (run_id, topic_id, source, source_url, source_title)
               VALUES (?, ?, 'fxmacrodata', 'https://example.test/calendar', 'Inflation')""",
            (run_id, topic_id),
        )
        conn.commit()

        def deny_marker(action, table, *unused):
            if action == sqlite3.SQLITE_INSERT and table == "schema_version":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(deny_marker)
        with pytest.raises(sqlite3.DatabaseError, match="authorized"):
            store._run_migrations(conn)
        conn.set_authorizer(None)
        assert conn.execute("SELECT max(version) FROM schema_version").fetchone()[0] == 5
        assert "event_identity" not in {row[1] for row in conn.execute("PRAGMA table_info(findings)")}
        assert conn.execute("SELECT source_url FROM findings").fetchone()[0] == "https://example.test/calendar"
        store._run_migrations(conn)
        assert tuple(conn.execute("SELECT source_url, event_identity FROM findings").fetchone()) == (
            "https://example.test/calendar", None,
        )
    finally:
        conn.close()


def test_concurrent_initialization_applies_each_version_once(legacy_store):
    path, _ = legacy_store
    barrier = threading.Barrier(8)

    def initialize(_):
        barrier.wait(timeout=5)
        return store.init_db()

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert list(executor.map(initialize, range(8))) == [path] * 8
    conn = store._connect()
    try:
        assert [row[0] for row in conn.execute("SELECT version FROM schema_version ORDER BY version")] == [1, 2, 3, 4, 5, 6, 7, 8]
    finally:
        conn.close()


def test_current_schema_check_succeeds_while_another_connection_holds_writer(legacy_store):
    store.init_db()
    writer = store._connect()
    reader = store._connect()
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO settings (key, value) VALUES ('held-writer', 'uncommitted')")
        reader.execute("PRAGMA busy_timeout=1")

        store._run_migrations(reader)

        assert not reader.in_transaction
        assert reader.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
        assert reader.execute("SELECT value FROM settings WHERE key = 'held-writer'").fetchone() is None
    finally:
        writer.rollback()
        writer.close()
        reader.close()


def test_pending_migration_after_committed_default_seeding(legacy_store):
    conn = store._connect()
    try:
        conn.execute("DELETE FROM settings WHERE key = 'daily_budget'")
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("daily_budget", "9.25"))
        conn.commit()

        store._run_migrations(conn)

        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 8
        assert conn.execute("SELECT value FROM settings WHERE key = 'daily_budget'").fetchone()[0] == "9.25"
        assert "cost_unknown" in {row[1] for row in conn.execute("PRAGMA table_info(research_runs)")}
    finally:
        conn.close()


def test_migration_retains_trigger_body_and_quoted_semicolons(legacy_store, monkeypatch):
    monkeypatch.setattr(store, "MIGRATIONS", {
        **store.MIGRATIONS,
        max(store.MIGRATIONS) + 1: """
CREATE TABLE migration_probe (value TEXT);
CREATE TRIGGER migration_probe_insert AFTER INSERT ON migration_probe BEGIN
    INSERT INTO settings(key, value) VALUES ('trigger-one', 'value;one');
    INSERT INTO settings(key, value) VALUES ('trigger-two', new.value);
END;
INSERT INTO migration_probe VALUES ('value;two');
""",
    })
    store.init_db()
    assert store.get_setting("trigger-one") == "value;one"
    assert store.get_setting("trigger-two") == "value;two"


@pytest.mark.parametrize("legacy_store", [4], indirect=True)
def test_version_four_upgrade_keeps_existing_usage_after_topic_removal(legacy_store):
    conn = store._connect()
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 4
        topic_id = conn.execute("INSERT INTO topics (name) VALUES ('Legacy topic')").lastrowid
        conn.executemany(
            """INSERT INTO research_runs (topic_id, run_date, token_cost, cost_unknown)
               VALUES (?, '2026-01-01 12:00:00', ?, ?)""",
            [(topic_id, 1.25, 0), (topic_id, 0.25, 1)],
        )
        conn.commit()
    finally:
        conn.close()

    store.init_db()
    assert store.get_daily_usage("2026-01-01") == (1.50, 1)
    assert store.remove_topic("Legacy topic")
    assert store.get_latest_completed_runs(topic_id) == []
    assert store.get_daily_usage("2026-01-01") == (1.50, 1)

@pytest.mark.parametrize("legacy_store", [6], indirect=True)
def test_discovery_receipts_backfill_only_last_known_nonblank_run(legacy_store):
    conn = store._connect()
    try:
        conn.executemany(
            """INSERT INTO discovery_topics
               (name, normalized_name, domain, first_surfaced, last_surfaced,
                surface_count, status, covered_at, last_run_ref)
               VALUES (?, ?, 'AI', '2026-07-10', '2026-07-20', ?, ?, ?, ?)""",
            [
                ("Gemma 4", store._normalize_discovery_name("Gemma 4"), 3,
                 "covered", "2026-07-14", "last-known"),
                ("First topic", store._normalize_discovery_name("First topic"), 1,
                 "surfaced", None, "first-known"),
                ("Blank ref", store._normalize_discovery_name("Blank ref"), 2,
                 "surfaced", None, ""),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    store.init_db()
    conn = store._connect()
    try:
        assert conn.execute("SELECT count(*) FROM discovery_run_receipts").fetchone()[0] == 2
    finally:
        conn.close()

    # Version 6 could reconstruct only the last recorded run's prior count,
    # status and date approximation, not any older identity/history.
    prior = store.record_discovery_run(
        ["Gemma 4"], domain="AI", run_ref="last-known", as_of="2026-07-20"
    )
    assert prior == [{
        "surface_count": 2, "last_surfaced": "2026-07-20",
        "status": "covered", "covered_at": "2026-07-14",
    }]
    assert store.match_discovery_topic("Gemma 4")["surface_count"] == 3
    assert store.record_discovery_run(
        ["First topic"], domain="AI", run_ref="first-known", as_of="2026-07-20"
    ) == [None]
    assert store.record_discovery_surfacing(
        "Blank ref", run_ref="", as_of="2026-07-21",
    )["surface_count"] == 3
