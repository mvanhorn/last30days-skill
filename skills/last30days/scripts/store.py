#!/usr/bin/env python3
"""SQLite research accumulator for last30days.

Stores topics, research runs, and findings with:
- WAL mode for safe concurrent access (cron + user)
- FTS5 full-text search with porter+unicode61 tokenizer
- URL-based dedup with engagement metric updates on re-sighting
- Lightweight schema migrations without external dependencies

Database location: ~/.local/share/last30days/research.db
"""

import argparse
import json
import math
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

SCRIPT_DIR = Path(__file__).parent.resolve()
sys.path.insert(0, str(SCRIPT_DIR))

from lib import dedupe, entity_extract, schema
from lib.private_files import prepare_private_sqlite_files

DB_DIR = Path.home() / ".local" / "share" / "last30days"
DB_PATH = DB_DIR / "research.db"

_db_override = None


def _get_db_path() -> Path:
    return _db_override or DB_PATH


@contextmanager
def scoped_db(db_path: Optional[Path]) -> Iterator[None]:
    """Route all store access inside the block to ``db_path``.

    ``None`` keeps the shared store. Scoped runs (``--save-dir``) use this so
    their findings land next to their briefs instead of leaking into the
    shared research.db that unscoped searches read.
    """
    global _db_override
    if db_path is None:
        yield
        return
    previous = _db_override
    _db_override = Path(db_path)
    try:
        yield
    finally:
        _db_override = previous


def ensure_private_db_files(db_path: Optional[Path] = None) -> Path:
    """Create/harden the research database and SQLite sidecars owner-only."""
    path = db_path or _get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return prepare_private_sqlite_files(path, create=True)


SCHEMA_V1 = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA cache_size=-64000;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    search_queries TEXT,
    schedule TEXT,
    enabled INTEGER DEFAULT 1,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS research_runs (
    id INTEGER PRIMARY KEY,
    topic_id INTEGER REFERENCES topics(id),
    run_date TEXT NOT NULL,
    source_mode TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    token_cost REAL,
    duration_seconds REAL,
    status TEXT DEFAULT 'completed',
    error_message TEXT,
    findings_new INTEGER DEFAULT 0,
    findings_updated INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES research_runs(id),
    topic_id INTEGER REFERENCES topics(id),
    source TEXT NOT NULL,
    source_url TEXT UNIQUE,
    source_title TEXT,
    author TEXT,
    content TEXT,
    summary TEXT,
    engagement_score REAL,
    relevance_score REAL,
    first_seen TEXT DEFAULT (datetime('now')),
    last_seen TEXT DEFAULT (datetime('now')),
    sighting_count INTEGER DEFAULT 1,
    dismissed INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_findings_topic ON findings(topic_id, first_seen);
CREATE INDEX IF NOT EXISTS idx_findings_source ON findings(source, topic_id);
CREATE INDEX IF NOT EXISTS idx_findings_url ON findings(source_url);

CREATE VIRTUAL TABLE IF NOT EXISTS findings_fts USING fts5(
    content, summary, source_title, author,
    tokenize='porter unicode61',
    content='findings',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS findings_ai AFTER INSERT ON findings BEGIN
    INSERT INTO findings_fts(rowid, content, summary, source_title, author)
    VALUES (new.id, new.content, new.summary, new.source_title, new.author);
END;

CREATE TRIGGER IF NOT EXISTS findings_ad AFTER DELETE ON findings BEGIN
    INSERT INTO findings_fts(findings_fts, rowid, content, summary, source_title, author)
    VALUES ('delete', old.id, old.content, old.summary, old.source_title, old.author);
END;

CREATE TRIGGER IF NOT EXISTS findings_au AFTER UPDATE ON findings BEGIN
    INSERT INTO findings_fts(findings_fts, rowid, content, summary, source_title, author)
    VALUES ('delete', old.id, old.content, old.summary, old.source_title, old.author);
    INSERT INTO findings_fts(rowid, content, summary, source_title, author)
    VALUES (new.id, new.content, new.summary, new.source_title, new.author);
END;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);
"""

_DEFAULT_SETTINGS = {
    "daily_budget": "5.00",
    "delivery_channel": "",
    "delivery_mode": "announce",
    "briefing_format": "concise",
    "default_schedule": "0 8 * * *",
}

_UPDATABLE_RUN_COLUMNS = frozenset({
    "source_mode",
    "prompt_tokens",
    "completion_tokens",
    "token_cost",
    "cost_unknown",
    "duration_seconds",
    "status",
    "error_message",
    "findings_new",
    "findings_updated",
})
_RUN_ACCOUNTING_COLUMNS = frozenset({"token_cost", "cost_unknown"})

_UPDATABLE_FINDING_COLUMNS = frozenset({
    "source",
    "source_url",
    "source_title",
    "author",
    "content",
    "summary",
    "engagement_score",
    "relevance_score",
    "last_seen",
    "sighting_count",
    "dismissed",
})

MIGRATIONS: Dict[int, str] = {
    2: """
CREATE TABLE IF NOT EXISTS finding_sightings (
    id INTEGER PRIMARY KEY,
    finding_id INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    run_id INTEGER REFERENCES research_runs(id) ON DELETE CASCADE,
    topic_id INTEGER REFERENCES topics(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_title TEXT,
    engagement_score REAL,
    relevance_score REAL,
    seen_at TEXT DEFAULT (datetime('now')),
    UNIQUE(run_id, finding_id)
);

CREATE INDEX IF NOT EXISTS idx_finding_sightings_run
    ON finding_sightings(run_id, topic_id);
CREATE INDEX IF NOT EXISTS idx_finding_sightings_topic_seen
    ON finding_sightings(topic_id, seen_at);
CREATE INDEX IF NOT EXISTS idx_finding_sightings_url
    ON finding_sightings(source_url);
""",
    3: """
CREATE TABLE IF NOT EXISTS discovery_topics (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    entity_key TEXT,
    domain TEXT,
    first_surfaced TEXT NOT NULL,
    last_surfaced TEXT NOT NULL,
    surface_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'surfaced' CHECK(status IN ('surfaced','covered')),
    covered_at TEXT,
    last_run_ref TEXT
);

CREATE INDEX IF NOT EXISTS idx_discovery_topics_status_surfaced
    ON discovery_topics(status, last_surfaced);
""",
    4: """
ALTER TABLE research_runs ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 1;
UPDATE research_runs SET cost_unknown = 0 WHERE token_cost > 0;
""",
    5: """
CREATE TABLE IF NOT EXISTS removed_run_usage (
    run_id INTEGER PRIMARY KEY,
    run_day TEXT,
    token_cost REAL,
    cost_unknown INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_removed_run_usage_day ON removed_run_usage(run_day);
""",
    6: """
DROP INDEX idx_findings_url;
ALTER TABLE findings RENAME COLUMN source_url TO event_identity;
ALTER TABLE findings ADD COLUMN source_url TEXT;
UPDATE findings SET source_url = event_identity, event_identity = NULL;
CREATE INDEX idx_findings_url ON findings(source_url);
CREATE UNIQUE INDEX idx_finding_identity ON findings(coalesce(event_identity, source_url));
""",
    7: """
CREATE TABLE IF NOT EXISTS discovery_run_receipts (
    run_ref TEXT NOT NULL,
    normalized_name TEXT NOT NULL REFERENCES discovery_topics(normalized_name)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    prior_surface_count INTEGER,
    prior_last_surfaced TEXT,
    prior_status TEXT,
    prior_covered_at TEXT,
    PRIMARY KEY(run_ref, normalized_name)
);

-- The old queue only retained each row's last run. Preserve that retry
-- guard using the old prior-state reconstruction; earlier IDs are unknown.
INSERT OR IGNORE INTO discovery_run_receipts
    (run_ref, normalized_name, prior_surface_count, prior_last_surfaced,
     prior_status, prior_covered_at)
SELECT last_run_ref, normalized_name,
       CASE WHEN surface_count > 1 OR status = 'covered'
            THEN MAX(0, surface_count - 1) END,
       last_surfaced, status, covered_at
FROM discovery_topics
WHERE last_run_ref IS NOT NULL AND last_run_ref <> '';
""",
    8: """
ALTER TABLE topics ADD COLUMN normalized_name TEXT;
""",
}


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """Open a connection with WAL mode and row factory."""
    path = ensure_private_db_files(db_path)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    # WAL lets readers coexist with one writer, but two writers (cron + user)
    # still contend for the write lock. Default busy_timeout is 0, so the loser
    # raises "database is locked" instantly; wait instead.
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(db_path: Optional[Path] = None) -> Path:
    """Create database and tables if they don't exist. Returns the DB path."""
    path = db_path or _get_db_path()
    conn = _connect(path)
    try:
        conn.executescript(SCHEMA_V1)
        if not conn.execute("SELECT 1 FROM schema_version WHERE version = 1").fetchone():
            conn.execute("INSERT OR IGNORE INTO schema_version (version) VALUES (1)")
        existing_settings = {row["key"] for row in conn.execute("SELECT key FROM settings")}
        missing_defaults = [
            (key, value) for key, value in _DEFAULT_SETTINGS.items()
            if key not in existing_settings
        ]
        if missing_defaults:
            conn.executemany(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                missing_defaults,
            )
        conn.commit()
        _run_migrations(conn)
        conn.commit()
        _backfill_owner_sightings(conn)
        _backfill_topic_normalized_names(conn)
    finally:
        conn.close()

    return path


def _run_migrations(conn: sqlite3.Connection):
    """Apply pending schema migrations."""
    current = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
    if current >= max(MIGRATIONS, default=0):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()[0] or 0
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            # executescript commits before running; keep DDL and its marker atomic.
            statement = ""
            for character in MIGRATIONS[version]:
                statement += character
                if character == ";" and sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _backfill_owner_sightings(conn: sqlite3.Connection) -> None:
    """Preserve legacy first observations before aggregate ownership can change."""
    marker = "_topic_sightings_backfilled_v1"
    if conn.execute("SELECT 1 FROM settings WHERE key = ?", (marker,)).fetchone():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM settings WHERE key = ?", (marker,)).fetchone():
            return
        conn.execute(
            """INSERT INTO finding_sightings
               (finding_id, run_id, topic_id, source, source_url, source_title,
                engagement_score, relevance_score, seen_at)
               SELECT f.id, NULL, f.topic_id, f.source, COALESCE(f.source_url, ''),
                      f.source_title, f.engagement_score, f.relevance_score, f.first_seen
               FROM findings f
               WHERE f.topic_id IS NOT NULL AND f.first_seen IS NOT NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM finding_sightings s
                     WHERE s.finding_id = f.id AND s.topic_id = f.topic_id
                       AND s.seen_at <= f.first_seen
                 )"""
        )
        conn.execute("INSERT INTO settings (key, value) VALUES (?, '1')", (marker,))


def _backfill_topic_normalized_names(conn: sqlite3.Connection) -> None:
    """Key existing topics on a normalized name without rewriting legacy rows.

    Legacy case-variant duplicates keep their rows and original names. The
    oldest enabled row owns the normalized key, or the oldest row if none
    is enabled. Other rows are disabled with normalized_name left NULL.
    The partial unique index is created after backfill.
    """
    if "normalized_name" not in {row[1] for row in conn.execute("PRAGMA table_info(topics)")}:
        return
    marker = "_topic_names_normalized_v1"
    if conn.execute("SELECT 1 FROM settings WHERE key = ?", (marker,)).fetchone():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM settings WHERE key = ?", (marker,)).fetchone():
            return
        claimed = set()
        for row in conn.execute(
            """SELECT id, name FROM topics WHERE normalized_name IS NULL
               ORDER BY (enabled IS TRUE) DESC, id"""
        ).fetchall():
            normalized = _normalize_topic_name(row["name"])
            if not normalized:
                # All-punctuation names have no usable key: keep the row as-is.
                continue
            if normalized in claimed:
                conn.execute("UPDATE topics SET enabled = 0 WHERE id = ?", (row["id"],))
                continue
            conn.execute(
                "UPDATE topics SET normalized_name = ? WHERE id = ?",
                (normalized, row["id"]),
            )
            claimed.add(normalized)
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_topics_normalized_name
               ON topics(normalized_name) WHERE normalized_name IS NOT NULL"""
        )
        conn.execute("INSERT INTO settings (key, value) VALUES (?, '1')", (marker,))


_FINDING_TOPICS_SQL = """
SELECT finding_id, topic_id,
       COALESCE(MIN(sighting_seen), MIN(legacy_first_seen)) AS first_seen
FROM (
    SELECT id AS finding_id, topic_id, NULL AS sighting_seen, first_seen AS legacy_first_seen
    FROM findings WHERE topic_id IS NOT NULL
    UNION ALL
    SELECT finding_id, topic_id, seen_at, NULL
    FROM finding_sightings WHERE topic_id IS NOT NULL
    UNION ALL
    SELECT f.id, r.topic_id, NULL, r.run_date FROM findings f
    JOIN research_runs r ON r.id = f.run_id WHERE r.topic_id IS NOT NULL
)
GROUP BY finding_id, topic_id
"""


def _normalize_topic_name(name: str) -> str:
    """Fold case and whitespace while keeping names like C++ and C# distinct."""
    normalized = " ".join(name.lower().split())
    # Punctuation-only names still use their exact legacy spelling.
    return normalized if any(char.isalnum() or char == "_" for char in normalized) else ""


def _find_topic_id(
    conn: sqlite3.Connection, name: str, *, prefer_exact: bool = False,
) -> Optional[int]:
    normalized = _normalize_topic_name(name)
    if prefer_exact:
        # A listing can still name a disabled legacy row exactly.
        row = conn.execute(
            """SELECT id FROM topics WHERE name = ? OR normalized_name = ?
               ORDER BY (name = ?) DESC LIMIT 1""",
            (name, normalized, name),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM topics WHERE normalized_name = ?", (normalized,)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT id FROM topics WHERE normalized_name IS NULL AND name = ?", (name,)
            ).fetchone()
    return row["id"] if row else None


def add_topic(
    name: str,
    search_queries: Optional[List[str]] = None,
    schedule: str = "0 8 * * *",
    *,
    update_existing: bool = True,
) -> Dict[str, Any]:
    """Add a topic, optionally preserving an existing topic's configuration."""
    init_db()
    conn = _connect()
    try:
        normalized = _normalize_topic_name(name)
        queries_json = json.dumps(search_queries) if search_queries else None

        if not normalized:
            # All-punctuation names have no usable identity key (the backfill
            # leaves such rows keyed on their exact string): keep normalized_name
            # NULL and upsert on the raw name, so '!!!' and '???' stay distinct.
            conn.execute(
                """INSERT INTO topics (name, normalized_name, search_queries, schedule)
                   VALUES (?, NULL, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                       search_queries = excluded.search_queries,
                       schedule = excluded.schedule,
                       updated_at = datetime('now')
                   WHERE ?""",
                (name, queries_json, schedule, update_existing),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM topics WHERE name = ?", (name,)
            ).fetchone()
            return dict(row)

        # Keep another writer from claiming the key between lookup and adoption.
        conn.execute("BEGIN IMMEDIATE")
        husk = conn.execute(
            """SELECT id FROM topics
               WHERE name = ? AND normalized_name IS NULL
                 AND NOT EXISTS (SELECT 1 FROM topics WHERE normalized_name = ?)""",
            (name, normalized),
        ).fetchone()
        if husk is not None:
            # The backfill disables legacy case-variant duplicates in place
            # (husk row: enabled=0, normalized_name NULL). With no row owning
            # the normalized key, a husk holding this exact name string makes
            # the INSERT below die on UNIQUE(name): adopt the husk instead —
            # claim the key and reactivate it, no second row.
            conn.execute(
                "UPDATE topics SET normalized_name = ?, enabled = 1 WHERE id = ?",
                (normalized, husk["id"]),
            )
            if update_existing:
                conn.execute(
                    """UPDATE topics SET search_queries = ?, schedule = ?,
                       updated_at = datetime('now') WHERE id = ?""",
                    (queries_json, schedule, husk["id"]),
                )
            row = conn.execute(
                "SELECT * FROM topics WHERE id = ?", (husk["id"],)
            ).fetchone()
            conn.commit()
            return dict(row)

        conn.execute(
            """INSERT INTO topics (name, normalized_name, search_queries, schedule)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(normalized_name) WHERE normalized_name IS NOT NULL DO UPDATE SET
                   search_queries = excluded.search_queries,
                   schedule = excluded.schedule,
                   updated_at = datetime('now')
               WHERE ?""",
            (name, normalized, queries_json, schedule, update_existing),
        )
        row = conn.execute(
            "SELECT * FROM topics WHERE normalized_name = ?", (normalized,)
        ).fetchone()
        conn.commit()
        return dict(row)
    finally:
        conn.close()


def remove_topic(name: str) -> bool:
    """Remove a topic from the watchlist. Returns True if found."""
    init_db()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        topic_id = _find_topic_id(conn, name, prefer_exact=True)
        if topic_id is None:
            return False
        findings = conn.execute(
            f"""WITH memberships AS ({_FINDING_TOPICS_SQL})
                SELECT f.id, f.topic_id, f.run_id, r.topic_id AS run_topic_id,
                       (SELECT MIN(m.topic_id) FROM memberships m
                        WHERE m.finding_id = f.id AND m.topic_id != ?) AS survivor
                FROM findings f
                LEFT JOIN research_runs r ON r.id = f.run_id
                WHERE f.id IN (SELECT finding_id FROM memberships WHERE topic_id = ?)""",
            (topic_id, topic_id),
        ).fetchall()
        for finding in findings:
            if finding["survivor"] is None:
                conn.execute("DELETE FROM findings WHERE id = ?", (finding["id"],))
                continue
            owner_id = finding["topic_id"]
            if owner_id == topic_id:
                owner_id = finding["survivor"]
            run_id = finding["run_id"]
            if finding["run_topic_id"] == topic_id:
                surviving_run = conn.execute(
                    """SELECT s.run_id FROM finding_sightings s
                       JOIN research_runs r ON r.id = s.run_id
                       WHERE s.finding_id = ? AND s.topic_id != ? AND r.topic_id != ?
                       ORDER BY s.seen_at DESC, s.id DESC LIMIT 1""",
                    (finding["id"], topic_id, topic_id),
                ).fetchone()
                run_id = surviving_run["run_id"] if surviving_run else None
            conn.execute(
                "UPDATE findings SET topic_id = ?, run_id = ? WHERE id = ?",
                (owner_id, run_id, finding["id"]),
            )
        conn.execute(
            """INSERT INTO removed_run_usage (run_id, run_day, token_cost, cost_unknown)
               SELECT id, date(run_date), token_cost, cost_unknown
               FROM research_runs WHERE topic_id = ?""",
            (topic_id,),
        )
        conn.execute("DELETE FROM research_runs WHERE topic_id = ?", (topic_id,))
        conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def list_topics() -> List[Dict[str, Any]]:
    """List all topics with stats."""
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            f"""WITH memberships AS ({_FINDING_TOPICS_SQL})
               SELECT t.*,
                      (SELECT COUNT(*) FROM memberships WHERE topic_id = t.id) as finding_count,
                      (SELECT MAX(run_date) FROM research_runs WHERE topic_id = t.id) as last_run,
                      (SELECT status FROM research_runs WHERE topic_id = t.id
                       ORDER BY created_at DESC, id DESC LIMIT 1) as last_status
               FROM topics t
               ORDER BY t.name"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_topic(name: str, *, prefer_exact: bool = False) -> Optional[Dict[str, Any]]:
    """Resolve the normalized owner, or prefer the listed name for history."""
    init_db()
    conn = _connect()
    try:
        topic_id = _find_topic_id(conn, name, prefer_exact=prefer_exact)
        if topic_id is None:
            return None
        row = conn.execute(
            "SELECT * FROM topics WHERE id = ?", (topic_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


class BudgetBlocked(Exception):
    """Watchlist spending is unavailable under the current daily limit."""


def record_run(
    topic_id: int,
    source_mode: str = "both",
    status: str = "completed",
    error_message: Optional[str] = None,
    duration_seconds: float = 0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    token_cost: Optional[float] = None,
    *,
    enforce_budget: bool = False,
) -> int:
    """Record a research run. Returns the run ID."""
    conn = _connect()
    try:
        if enforce_budget:
            conn.execute("BEGIN IMMEDIATE")
        started = conn.execute("SELECT datetime('now')").fetchone()[0]
        if enforce_budget:
            row = conn.execute("SELECT value FROM settings WHERE key='daily_budget'").fetchone()
            try:
                limit = parse_budget(row[0] if row else _DEFAULT_SETTINGS["daily_budget"])
            except ValueError as exc:
                raise BudgetBlocked(f"Invalid daily_budget setting ({exc}); refusing to run until reconfigured") from exc
            cost, unknown = _daily_usage(conn, started[:10])
            if cost >= limit:
                raise BudgetBlocked(f"Budget exceeded: ${cost:.2f}/${limit:.2f}")
            if unknown:
                raise BudgetBlocked(f"Budget unknown: {unknown} run(s) today have unreported provider charges")
        cursor = conn.execute(
            """INSERT INTO research_runs
               (id, topic_id, run_date, source_mode, status, error_message,
                duration_seconds, prompt_tokens, completion_tokens, token_cost, cost_unknown)
               VALUES (
                   max(coalesce((SELECT max(id) FROM research_runs), 0),
                       coalesce((SELECT max(run_id) FROM removed_run_usage), 0)) + 1,
                   ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
               )""",
            (
                topic_id, started, source_mode, status, error_message,
                duration_seconds, prompt_tokens, completion_tokens, token_cost,
                int(token_cost is None),
            ),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def update_run(run_id: int, **kwargs):
    """Update a research run's fields."""
    conn = _connect()
    try:
        invalid_columns = sorted(set(kwargs) - _UPDATABLE_RUN_COLUMNS)
        if invalid_columns:
            raise ValueError(
                f"Invalid run update fields: {', '.join(invalid_columns)}"
            )
        sets = ", ".join(f"{k} = ?" for k in kwargs)
        values = list(kwargs.values()) + [run_id]
        updated = conn.execute(f"UPDATE research_runs SET {sets} WHERE id = ?", values)
        if updated.rowcount == 0:
            usage = {key: value for key, value in kwargs.items() if key in _RUN_ACCOUNTING_COLUMNS}
            if usage:
                sets = ", ".join(f"{key} = ?" for key in usage)
                conn.execute(
                    f"UPDATE removed_run_usage SET {sets} WHERE run_id = ?",
                    [*usage.values(), run_id],
                )
        conn.commit()
    finally:
        conn.close()


def get_latest_completed_runs(topic_id: int, limit: int = 2) -> List[Dict[str, Any]]:
    """Return newest completed runs for a topic."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT * FROM research_runs
               WHERE topic_id = ? AND status = 'completed'
               ORDER BY datetime(run_date) DESC, id DESC
               LIMIT ?""",
            (topic_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


_SUPPORTS_RETURNING = sqlite3.sqlite_version_info >= (3, 35, 0)


def _merge_finding_scores(target: Dict[str, Any], incoming: Dict[str, Any]) -> None:
    """Keep the higher engagement and relevance scores when collapsing duplicate URLs."""
    prev_eng = target.get("engagement_score") or 0
    new_eng = incoming.get("engagement_score") or 0
    if new_eng > prev_eng:
        target["engagement_score"] = new_eng
    prev_rel = target.get("relevance_score") or 0
    new_rel = incoming.get("relevance_score") or 0
    if new_rel > prev_rel:
        target["relevance_score"] = new_rel


def _event_identity(finding: Dict[str, Any]) -> str | None:
    if finding.get("source") == "fxmacrodata" and finding.get("event_key"):
        return f"fxmacrodata:{finding['event_key']}"
    return None


def store_findings(
    run_id: int,
    topic_id: int,
    findings: List[Dict[str, Any]],
    *,
    count_by_topic: bool = False,
) -> Dict[str, int]:
    """Store deduplicated findings and count new/updated identities.

    FX releases can share a citation URL, so distinguish them by event.
    """
    by_url: Dict[str, Dict[str, Any]] = {}
    for f in findings:
        url = f.get("source_url") or f.get("url")
        if not url:
            continue
        key = _event_identity(f) or url
        existing_in_batch = by_url.get(key)
        if existing_in_batch is None:
            by_url[key] = dict(f, source_url=url)
        else:
            _merge_finding_scores(existing_in_batch, f)
    with_urls: List[tuple[str, Dict[str, Any]]] = list(by_url.items())

    if not with_urls:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE research_runs SET findings_new = 0, findings_updated = 0 WHERE id = ?",
                (run_id,),
            )
            conn.commit()
        finally:
            conn.close()
        return {"new": 0, "updated": 0}

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        topic_updated_count = None
        if count_by_topic:
            urls = list(by_url)
            placeholders = ",".join("?" for _ in urls)
            topic_updated_count = conn.execute(
                f"""SELECT COUNT(*) FROM findings f
                    LEFT JOIN research_runs r ON r.id = f.run_id
                    WHERE coalesce(f.event_identity, f.source_url) IN ({placeholders})
                      AND (f.topic_id = ? OR r.topic_id = ? OR f.id IN (
                          SELECT finding_id FROM finding_sightings WHERE topic_id = ?
                      ))""",
                (*urls, topic_id, topic_id, topic_id),
            ).fetchone()[0]
        conn.executemany(
            """INSERT INTO finding_sightings
               (finding_id, topic_id, source, source_url, source_title,
                engagement_score, relevance_score, seen_at)
               SELECT f.id, r.topic_id, f.source, f.source_url, f.source_title,
                      f.engagement_score, f.relevance_score, r.run_date
               FROM findings f
               JOIN research_runs r ON r.id = f.run_id
               JOIN topics t ON t.id = r.topic_id
               WHERE coalesce(f.event_identity, f.source_url) = ? AND f.topic_id IS NOT r.topic_id
                 AND NOT EXISTS (
                     SELECT 1 FROM finding_sightings s
                     WHERE s.finding_id = f.id AND s.topic_id = r.topic_id
                 )""",
            ((url,) for url in by_url),
        )
        upsert_sql = """INSERT INTO findings
               (run_id, topic_id, source, source_url, source_title,
                author, content, summary, engagement_score, relevance_score, event_identity)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(coalesce(event_identity, source_url)) DO UPDATE SET
                   source_url = excluded.source_url,
                   last_seen = datetime('now'),
                   sighting_count = max(coalesce(sighting_count, 1), 1) + 1,
                   engagement_score = max(
                       coalesce(engagement_score, 0), excluded.engagement_score),
                   run_id = excluded.run_id"""
        upsert_rows = [
            (
                run_id,
                topic_id,
                f.get("source", "unknown"),
                f["source_url"],
                f.get("source_title") or f.get("title", ""),
                f.get("author", ""),
                f.get("content") or f.get("text", ""),
                f.get("summary", ""),
                f.get("engagement_score") or 0,
                f.get("relevance_score", 0),
                _event_identity(f),
            )
            for url, f in with_urls
        ]
        if _SUPPORTS_RETURNING:
            new_count = 0
            updated_count = 0
            rows_by_url: Dict[str, sqlite3.Row] = {}
            returning_sql = f"{upsert_sql} RETURNING id, coalesce(event_identity, source_url) AS identity_key, sighting_count"
            for params in upsert_rows:
                row = conn.execute(returning_sql, params).fetchone()
                rows_by_url[row["identity_key"]] = row
                if row["sighting_count"] == 1:
                    new_count += 1
                else:
                    updated_count += 1
            _record_sightings(conn, run_id, topic_id, with_urls, rows_by_url)
        else:
            urls = [url for url, _ in with_urls]
            placeholders = ",".join("?" for _ in urls)
            existing_urls = {
                row["identity_key"]
                for row in conn.execute(
                    f"""SELECT coalesce(event_identity, source_url) AS identity_key
                        FROM findings WHERE coalesce(event_identity, source_url) IN ({placeholders})""",
                    urls,
                ).fetchall()
            }
            unique_new = len(set(urls) - existing_urls)
            new_count = unique_new
            updated_count = len(with_urls) - unique_new
            conn.executemany(upsert_sql, upsert_rows)
            _record_sightings(conn, run_id, topic_id, with_urls)
        if topic_updated_count is not None:
            updated_count = topic_updated_count
            new_count = len(with_urls) - updated_count
        conn.execute(
            "UPDATE research_runs SET findings_new = ?, findings_updated = ? WHERE id = ?",
            (new_count, updated_count, run_id),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.rollback()
        if exc.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
            raise
        if conn.execute("SELECT 1 FROM removed_run_usage WHERE run_id = ?", (run_id,)).fetchone():
            return {"new": 0, "updated": 0}
        raise
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()

    return {"new": new_count, "updated": updated_count}


def _record_sightings(
    conn: sqlite3.Connection,
    run_id: int,
    topic_id: int,
    findings_with_urls: List[tuple[str, Dict[str, Any]]],
    existing_by_url: Optional[Dict[str, sqlite3.Row]] = None,
) -> None:
    """Record the findings observed during this run.

    The aggregate findings table keeps one row per identity and updates that row on
    re-sighting. This ledger preserves the run/topic membership needed for
    watchlist deltas and dossiers.
    """
    if not findings_with_urls:
        return

    by_url = {url: finding for url, finding in findings_with_urls}
    rows_by_url = dict(existing_by_url or {})

    missing_urls = [url for url in by_url if url not in rows_by_url]
    if missing_urls:
        placeholders = ",".join("?" for _ in missing_urls)
        rows = conn.execute(
            f"""SELECT id, coalesce(event_identity, source_url) AS identity_key
                FROM findings WHERE coalesce(event_identity, source_url) IN ({placeholders})""",
            missing_urls,
        ).fetchall()
        rows_by_url.update({row["identity_key"]: row for row in rows})

    sighting_rows = []
    for url, finding in by_url.items():
        row = rows_by_url.get(url)
        if row is None:
            continue
        sighting_rows.append((
            row["id"],
            run_id,
            topic_id,
            finding.get("source", "unknown"),
            finding["source_url"],
            finding.get("source_title") or finding.get("title", ""),
            finding.get("engagement_score") if finding.get("engagement_score") is not None else 0,
            finding.get("relevance_score") if finding.get("relevance_score") is not None else 0,
        ))

    if not sighting_rows:
        return

    conn.executemany(
        """INSERT INTO finding_sightings
           (finding_id, run_id, topic_id, source, source_url, source_title,
            engagement_score, relevance_score)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(run_id, finding_id) DO UPDATE SET
             topic_id = excluded.topic_id,
             source = excluded.source,
             source_url = excluded.source_url,
             source_title = excluded.source_title,
             engagement_score = excluded.engagement_score,
             relevance_score = excluded.relevance_score""",
        sighting_rows,
    )


def get_sightings_for_run(topic_id: int, run_id: int) -> List[Dict[str, Any]]:
    """Return findings observed for a topic during a specific run."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT s.*, f.event_identity FROM finding_sightings s
               JOIN findings f ON f.id = s.finding_id
               WHERE s.topic_id = ? AND s.run_id = ?
               ORDER BY s.id""",
            (topic_id, run_id),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def compute_topic_delta(topic_id: int) -> Dict[str, Any]:
    """Compare the latest completed watchlist run with the previous run."""
    runs = get_latest_completed_runs(topic_id, limit=2)
    topic = _get_topic_by_id(topic_id)
    topic_name = topic["name"] if topic else str(topic_id)
    if len(runs) < 2:
        return {
            "topic": topic_name,
            "status": "insufficient_history",
            "message": "Need at least two completed runs to compute a delta.",
        }

    current_run, previous_run = runs[0], runs[1]
    current = _sightings_by_url(get_sightings_for_run(topic_id, current_run["id"]))
    previous = _sightings_by_url(get_sightings_for_run(topic_id, previous_run["id"]))

    for run, observed in ((current_run, current), (previous_run, previous)):
        expected = (run["findings_new"] or 0) + (run["findings_updated"] or 0)
        if len(observed) < expected:
            return {
                "topic": topic_name,
                "status": "insufficient_history",
                "message": "Missing recorded sightings. Need two completed runs with complete history.",
            }

    current_urls = set(current)
    previous_urls = set(previous)
    new_urls = sorted(current_urls - previous_urls)
    continued_urls = sorted(current_urls & previous_urls)
    dropped_urls = sorted(previous_urls - current_urls)

    findings = {
        "new": [current[url] for url in new_urls],
        "continued": [current[url] for url in continued_urls],
        "dropped": [previous[url] for url in dropped_urls],
    }

    return {
        "topic": topic_name,
        "status": "ok",
        "current_run_id": current_run["id"],
        "previous_run_id": previous_run["id"],
        "new": len(new_urls),
        "continued": len(continued_urls),
        "dropped": len(dropped_urls),
        "sources": _delta_source_counts(findings),
        "findings": findings,
    }


def _get_topic_by_id(topic_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _sightings_by_url(sightings: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index sightings by release identity or URL for run-to-run delta comparisons.

    URL-less sightings are intentionally excluded because there is no stable
    cross-run identity to classify them as new, continued, or dropped.
    """
    return {
        (sighting.get("event_identity") or sighting["source_url"]): sighting
        for sighting in sightings
        if sighting.get("source_url")
    }


def _delta_source_counts(
    findings: Dict[str, List[Dict[str, Any]]]
) -> Dict[str, Dict[str, int]]:
    sources = sorted({
        finding.get("source") or "unknown"
        for group in findings.values()
        for finding in group
    })
    counts = {
        source: {"new": 0, "continued": 0, "dropped": 0}
        for source in sources
    }
    for group_name, group in findings.items():
        for finding in group:
            source = finding.get("source") or "unknown"
            counts[source][group_name] += 1
    return counts


def get_new_findings(
    topic_id: int,
    since: Optional[str] = None,
    before: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Get findings by their first observation for this topic within the date bounds."""
    conn = _connect()
    try:
        date_filter = ""
        parameters: List[Any] = [topic_id]
        if since:
            date_filter += " AND m.first_seen >= ?"
            parameters.append(since)
        if before:
            date_filter += " AND m.first_seen < ?"
            parameters.append(before)
        rows = conn.execute(
            f"""WITH memberships AS ({_FINDING_TOPICS_SQL})
                SELECT f.*, m.first_seen AS topic_first_seen FROM findings f
                JOIN memberships m ON m.finding_id = f.id
                WHERE m.topic_id = ? AND f.dismissed = 0{date_filter}
                ORDER BY m.first_seen DESC""",
            parameters,
        ).fetchall()
        findings = [dict(r) for r in rows]
        for finding in findings:
            finding["first_seen"] = finding.pop("topic_first_seen")
        return findings
    finally:
        conn.close()


_FTS_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def _fts_query_expression(query: str) -> str:
    """Build a literal FTS5 AND-query expression from arbitrary user text."""
    if not isinstance(query, str):
        return ""
    tokens = _FTS_TOKEN.findall(query)
    return " AND ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


def search_findings(query: str, limit: int = 20) -> List[Dict[str, Any]]:
    """FTS5 search across all findings with BM25 ranking."""
    expression = _fts_query_expression(query)
    if not expression or limit <= 0:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT f.*, bm25(findings_fts) as rank, t.name as topic_name
               FROM findings_fts
               JOIN findings f ON f.id = findings_fts.rowid
               LEFT JOIN topics t ON t.id = f.topic_id
               WHERE findings_fts MATCH ? AND f.dismissed = 0
               ORDER BY rank
               LIMIT ?""",
            (expression, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def update_finding(finding_id: int, **kwargs):
    """Update a finding's fields."""
    conn = _connect()
    try:
        invalid_columns = sorted(set(kwargs) - _UPDATABLE_FINDING_COLUMNS)
        if invalid_columns:
            raise ValueError(
                f"Invalid finding update fields: {', '.join(invalid_columns)}"
            )
        sets = ", ".join(f"{k} = ?" for k in kwargs)
        values = list(kwargs.values()) + [finding_id]
        conn.execute(f"UPDATE findings SET {sets} WHERE id = ?", values)
        conn.commit()
    finally:
        conn.close()


def delete_finding(finding_id: int):
    """Delete a finding."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM findings WHERE id = ?", (finding_id,))
        conn.commit()
    finally:
        conn.close()


def dismiss_finding(finding_id: int):
    """Mark a finding as dismissed."""
    update_finding(finding_id, dismissed=1)


DISCOVERY_QUEUE_OVERLAP_THRESHOLD = 0.6


def _normalize_discovery_name(name: str) -> str:
    """Queue identity: lowercased, punctuation-stripped, whitespace-collapsed
    (thin alias for dedupe.normalize_text)."""
    return dedupe.normalize_text(name)


def _discovery_entity_key(name: str) -> str:
    """Sorted joined significant tokens, computed once at write time."""
    return " ".join(sorted(entity_extract.extract_text_entities(name)))


def _discovery_anchor_entities(name: str) -> set[str]:
    """Anchor tokens for fuzzy matching: capitalized, all-caps, or
    digit-bearing words minus stopwords (product/person/version anchors).

    Generic lowercase words ("chat", "templates") are excluded so two angles
    on the same subject ("Gemma 4 chat templates" / "Gemma 4 tool calling
    fixes") cross-match while different subjects sharing filler words don't.
    """
    anchors = set()
    for word in re.sub(r"[^\w\s]", " ", name).split():
        lower = word.casefold()
        if lower in entity_extract.ENTITY_STOPWORDS:
            continue
        if entity_extract.has_anchor_signal(word):
            anchors.add(lower)
    return anchors


def record_discovery_surfacing(
    name: str,
    domain: str = "",
    run_ref: str = "",
    as_of: str = "",
    inherit_covered_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Upsert a queue row by normalized name.

    A fresh topic inserts with surface_count 1; re-surfacing the same
    normalized name increments the count and refreshes last_surfaced and
    last_run_ref (first_surfaced never changes). Returns the resulting row.

    A resurfacing with a blank domain (e.g. a global-trending sweep with no
    domain) never blanks a domain recorded by an earlier, domain-scoped
    surfacing - the stored domain only changes when the incoming domain is
    non-empty. ``domain`` is normalized to "" here (never NULL bound) so the
    column's storage convention stays consistent regardless of whether a
    caller passes "" or None.

    ``inherit_covered_at`` makes a FRESH row be born covered (status
    'covered', covered_at set to the given date). Callers pass it when this
    name fuzzy-matched an already-covered prior row, so a user's covered
    mark survives judge naming drift instead of forking into a fresh
    uncovered row. An existing row's status/covered_at are never modified
    by this function - the ON CONFLICT path deliberately ignores it.

    A non-blank run_ref is counted at most once per normalized name, even
    if other runs surface it before a retry. Blank run_refs retain the old
    every-call-increments behavior.
    """
    init_db()
    conn = _connect()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            prior = _discovery_prior(conn, name, run_ref)
            return _record_discovery_surfacing(
                conn, name, domain, run_ref, as_of, inherit_covered_at, prior,
            )
    finally:
        conn.close()


def _discovery_prior(
    conn: sqlite3.Connection, name: str, run_ref: str,
) -> Optional[Dict[str, Any]]:
    """Return the recorded pre-run snapshot on retry, otherwise match live."""
    if run_ref:
        receipt = conn.execute(
            """SELECT prior_surface_count AS surface_count,
                      prior_last_surfaced AS last_surfaced,
                      prior_status AS status, prior_covered_at AS covered_at
               FROM discovery_run_receipts
               WHERE run_ref = ? AND normalized_name = ?""",
            (run_ref, _normalize_discovery_name(name)),
        ).fetchone()
        if receipt is not None:
            return None if receipt["surface_count"] is None else dict(receipt)
    prior = _match_discovery_topic(conn, name)
    return (
        {key: prior[key] for key in ("surface_count", "last_surfaced", "status", "covered_at")}
        if prior is not None else None
    )


def _record_discovery_surfacing(
    conn: sqlite3.Connection,
    name: str,
    domain: str,
    run_ref: str,
    as_of: str,
    inherit_covered_at: Optional[str],
    prior: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Record a surfacing and its snapshot in the caller's transaction."""
    normalized = _normalize_discovery_name(name)
    should_record = True
    if run_ref:
        receipt = conn.execute(
            """INSERT OR IGNORE INTO discovery_run_receipts
                   (run_ref, normalized_name, prior_surface_count, prior_last_surfaced,
                    prior_status, prior_covered_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                run_ref, normalized,
                prior["surface_count"] if prior is not None else None,
                prior["last_surfaced"] if prior is not None else None,
                prior["status"] if prior is not None else None,
                prior["covered_at"] if prior is not None else None,
            ),
        )
        should_record = receipt.rowcount == 1
    if should_record:
        conn.execute(
            """INSERT INTO discovery_topics
               (name, normalized_name, entity_key, domain, first_surfaced,
                last_surfaced, surface_count, last_run_ref, status, covered_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
               ON CONFLICT(normalized_name) DO UPDATE SET
                   surface_count = surface_count + 1,
                   last_surfaced = excluded.last_surfaced,
                   last_run_ref = excluded.last_run_ref,
                   domain = CASE WHEN excluded.domain <> '' THEN excluded.domain ELSE domain END""",
            (
                name, normalized, _discovery_entity_key(name), domain or "",
                as_of, as_of, run_ref, "covered" if inherit_covered_at else "surfaced",
                inherit_covered_at,
            ),
        )
    row = conn.execute(
        "SELECT * FROM discovery_topics WHERE normalized_name = ?", (normalized,),
    ).fetchone()
    if row is None:
        raise sqlite3.IntegrityError("Discovery receipt has no matching queue row")
    return dict(row)


def record_discovery_run(
    names: List[str], *, domain: str, run_ref: str, as_of: str,
) -> List[Optional[Dict[str, Any]]]:
    """Atomically record a whole run and return its original queue priors.

    Compute every prior before recording any sibling, so topics in a single
    report never cross-annotate. A retry reuses the persisted pre-run
    snapshots, even if other runs or user actions have since changed the queue.
    """
    init_db()
    conn = _connect()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            priors = [_discovery_prior(conn, name, run_ref) for name in names]
            for name, prior in zip(names, priors):
                inherit_covered_at = None
                if prior and prior["status"] == "covered":
                    inherit_covered_at = prior["covered_at"] or prior["last_surfaced"]
                _record_discovery_surfacing(
                    conn, name, domain, run_ref, as_of, inherit_covered_at, prior,
                )
            return priors
    finally:
        conn.close()


def match_discovery_topic(name: str) -> Optional[Dict[str, Any]]:
    """Find the queue row a topic name refers to, or None.

    Exact normalized-name match wins; otherwise the best entity-overlap match
    at or above DISCOVERY_QUEUE_OVERLAP_THRESHOLD. Overlap is the better of
    the full entity_key token overlap and the anchor-token overlap (see
    _discovery_anchor_entities) - full-token overlap alone dilutes the subject
    anchor with generic words, so same-subject near-duplicates would never
    clear a conservative floor. Matching NEVER merges rows: a fuzzy match only
    annotates the incoming topic with the prior row's context.
    """
    init_db()
    conn = _connect()
    try:
        return _match_discovery_topic(conn, name)
    finally:
        conn.close()


def _match_discovery_topic(
    conn: sqlite3.Connection, name: str,
) -> Optional[Dict[str, Any]]:
    normalized = _normalize_discovery_name(name)
    row = conn.execute(
        "SELECT * FROM discovery_topics WHERE normalized_name = ?",
        (normalized,),
    ).fetchone()
    if row:
        return dict(row)

    entities = entity_extract.extract_text_entities(name)
    anchors = _discovery_anchor_entities(name)
    if not entities and not anchors:
        return None
    best: Optional[sqlite3.Row] = None
    best_overlap = 0.0
    for candidate in conn.execute("SELECT * FROM discovery_topics").fetchall():
        candidate_entities = set((candidate["entity_key"] or "").split())
        overlap = max(
            entity_extract.entity_overlap(entities, candidate_entities),
            entity_extract.entity_overlap(
                anchors, _discovery_anchor_entities(candidate["name"])
            ),
        )
        if overlap > best_overlap:
            best, best_overlap = candidate, overlap
    if best is not None and best_overlap >= DISCOVERY_QUEUE_OVERLAP_THRESHOLD:
        return dict(best)
    return None


def list_discovery_queue(status: Optional[str] = None) -> List[Dict[str, Any]]:
    """List queue rows, newest surfacing first, optionally filtered by status."""
    init_db()
    conn = _connect()
    try:
        if status:
            rows = conn.execute(
                """SELECT * FROM discovery_topics WHERE status = ?
                   ORDER BY last_surfaced DESC, id DESC""",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM discovery_topics ORDER BY last_surfaced DESC, id DESC"
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def mark_discovery_covered(name: str, as_of: str) -> Optional[Dict[str, Any]]:
    """Mark a queued topic covered by EXACT normalized name.

    Returns the updated row, or None when no row matches - callers must error
    loudly on None, never silently no-op. Fuzzy matching is deliberately not
    offered here: covering mutates state, so it demands the exact name.
    """
    init_db()
    normalized = _normalize_discovery_name(name)
    conn = _connect()
    try:
        cursor = conn.execute(
            """UPDATE discovery_topics
               SET status = 'covered', covered_at = ?
               WHERE normalized_name = ?""",
            (as_of, normalized),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM discovery_topics WHERE normalized_name = ?",
            (normalized,),
        ).fetchone()
        return dict(row)
    finally:
        conn.close()


def get_daily_usage(date: Optional[str] = None) -> tuple[float, int]:
    """Get the known cost and count of unknown-cost runs for one UTC day."""
    conn = _connect()
    try:
        return _daily_usage(conn, date)
    finally:
        conn.close()


def _daily_usage(conn: sqlite3.Connection, date: Optional[str] = None) -> tuple[float, int]:
    date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        """SELECT coalesce(sum(token_cost), 0), coalesce(sum(cost_unknown = 1), 0)
           FROM (
               SELECT token_cost, cost_unknown FROM research_runs WHERE date(run_date) = date(?1)
               UNION ALL
               SELECT token_cost, cost_unknown FROM removed_run_usage WHERE run_day = date(?1)
           )""",
        (date,),
    ).fetchone()
    return row[0], row[1]


def get_daily_cost(date: Optional[str] = None) -> float:
    """Get total token cost for a given day (default: today)."""
    return get_daily_usage(date)[0]


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    """Get a setting value."""
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def set_setting(key: str, value: str):
    """Set a setting value."""
    init_db()
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO settings (key, value, updated_at)
               VALUES (?, ?, datetime('now'))
               ON CONFLICT(key) DO UPDATE SET
                   value = excluded.value,
                   updated_at = datetime('now')""",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def parse_budget(raw: object) -> float:
    """Parse and validate a finite non-negative daily budget value."""
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"Invalid daily_budget value: {raw!r}")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("Invalid daily_budget value: empty")
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid daily_budget value: {raw!r}") from exc
        if not dec.is_finite() or dec < 0:
            raise ValueError(
                f"Invalid daily_budget value: {raw!r} (must be a finite number >= 0)"
            )
        try:
            value = float(dec)
        except OverflowError as exc:
            raise ValueError(f"Invalid daily_budget value: {raw!r} (overflow)") from exc
    elif isinstance(raw, (int, float)):
        if raw < 0:
            raise ValueError(
                f"Invalid daily_budget value: {raw!r} (must be a finite number >= 0)"
            )
        try:
            value = float(raw)
        except OverflowError as exc:
            raise ValueError(f"Invalid daily_budget value: {raw!r} (overflow)") from exc
    else:
        raise ValueError(f"Invalid daily_budget value: {raw!r}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(
            f"Invalid daily_budget value: {raw!r} (must be a finite number >= 0)"
        )
    return 0.0 if value == 0 else value


def get_stats() -> Dict[str, Any]:
    """Get overall database stats."""
    conn = _connect()
    try:
        topic_count = conn.execute("SELECT COUNT(*) FROM topics WHERE enabled = 1").fetchone()[0]
        finding_count = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]

        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        runs_7d = conn.execute(
            "SELECT COUNT(*) FROM research_runs WHERE run_date >= ?", (week_ago,)
        ).fetchone()[0]
        successful_7d = conn.execute(
            "SELECT COUNT(*) FROM research_runs WHERE run_date >= ? AND status = 'completed'",
            (week_ago,),
        ).fetchone()[0]
        failed_7d = conn.execute(
            "SELECT COUNT(*) FROM research_runs WHERE run_date >= ? AND status = 'failed'",
            (week_ago,),
        ).fetchone()[0]
        cost_7d = conn.execute(
            """SELECT COALESCE(SUM(token_cost), 0)
               FROM (
                   SELECT token_cost FROM research_runs WHERE run_date >= ?1
                   UNION ALL
                   SELECT token_cost FROM removed_run_usage WHERE run_day >= ?1
               )""",
            (week_ago,),
        ).fetchone()[0]

        sources = {}
        for row in conn.execute(
            "SELECT source, COUNT(*) as cnt FROM findings GROUP BY source"
        ).fetchall():
            sources[row["source"]] = row["cnt"]

        db_path = _get_db_path()
        db_size = db_path.stat().st_size if db_path.exists() else 0

        return {
            "topics_active": topic_count,
            "total_findings": finding_count,
            "db_size_bytes": db_size,
            "runs_7d": runs_7d,
            "successful_7d": successful_7d,
            "failed_7d": failed_7d,
            "cost_7d": cost_7d,
            "sources": sources,
            "daily_budget": get_setting("daily_budget", "5.00"),
        }
    finally:
        conn.close()


def get_trending(days: int = 7) -> List[Dict[str, Any]]:
    """Get topics ranked by recent finding activity."""
    conn = _connect()
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = conn.execute(
            f"""WITH memberships AS ({_FINDING_TOPICS_SQL})
               SELECT t.name, t.id,
                      COUNT(f.id) as new_findings,
                      COALESCE(SUM(f.engagement_score), 0) as total_engagement
               FROM topics t
               LEFT JOIN memberships m ON m.topic_id = t.id
               LEFT JOIN findings f ON f.id = m.finding_id AND m.first_seen >= ?
               WHERE t.enabled = 1
               GROUP BY t.id
               ORDER BY new_findings DESC""",
            (since,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def finding_from_candidate(candidate: schema.Candidate) -> Dict[str, Any]:
    """Convert a ranked candidate into a persisted finding."""
    primary_item = schema.candidate_primary_item(candidate)
    corroborating_sources = [
        source for source in schema.candidate_sources(candidate)
        if source and source != candidate.source
    ]
    summary = candidate.explanation or candidate.snippet or ""
    if corroborating_sources:
        prefix = f"Also seen in: {', '.join(corroborating_sources)}."
        summary = f"{prefix} {summary}".strip()
    body = (
        primary_item.body
        if primary_item and primary_item.body
        else candidate.snippet or candidate.title
    )
    author = primary_item.author if primary_item and primary_item.author else ""
    return {
        "source": candidate.source or "unknown",
        "source_url": candidate.url,
        **_release_fields(primary_item),
        "source_title": candidate.title,
        "author": author,
        "content": body,
        "summary": summary,
        "engagement_score": candidate.engagement or 0,
        "relevance_score": candidate.final_score or candidate.rerank_score or candidate.local_relevance,
    }


def _release_fields(item: schema.SourceItem | None) -> dict[str, str]:
    if item and item.source == "fxmacrodata" and item.metadata.get("event_key"):
        return {"event_key": str(item.metadata["event_key"])}
    return {}


def findings_from_report(
    report: schema.Report,
    *,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Convert report into persisted findings.

    Uses ranked candidates (post-rerank) when available for quality scores and explanations.
    Supplements with raw items from items_by_source for HN/PM that didn't rank highly
    but are valuable for watchlist persistence. When ranked_candidates is empty
    (degraded path — rerank failed or was skipped), falls back to supplementing
    all sources from items_by_source so findings aren't silently dropped.
    """
    findings: List[Dict[str, Any]] = []
    seen_by_url: Dict[str, Dict[str, Any]] = {}

    for candidate in report.ranked_candidates:
        converted = finding_from_candidate(candidate)
        key = _event_identity(converted) or candidate.url
        if key and key in seen_by_url:
            _merge_finding_scores(seen_by_url[key], converted)
            continue
        findings.append(converted)
        if candidate.url:
            seen_by_url[key] = converted

    supplement_sources = (
        list(report.items_by_source)
        if not report.ranked_candidates
        else ["hackernews", "polymarket"]
    )
    for source_name in supplement_sources:
        if source_name not in report.items_by_source:
            continue
        for item in report.items_by_source[source_name]:
            converted = {
                "source": source_name,
                "source_url": item.url,
                **_release_fields(item),
                "source_title": item.title,
                "author": item.author or "",
                "content": item.body or "",
                "summary": item.snippet or (item.body[:500] if item.body else ""),
                "engagement_score": item.engagement_score or 0.0,
                "relevance_score": item.local_relevance or 0.5,
            }
            key = _event_identity(converted) or item.url
            if key and key in seen_by_url:
                _merge_finding_scores(seen_by_url[key], converted)
                continue
            findings.append(converted)
            if item.url:
                seen_by_url[key] = converted

    return findings[:limit] if limit is not None else findings


def _since_cutoff(value: str) -> str:
    if re.fullmatch(r"[0-9]+d", value) is None:
        raise argparse.ArgumentTypeError(
            "must be a non-negative integer duration like 7d"
        )
    try:
        days = int(value[:-1])
        return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    except (ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError("duration is out of range") from exc


def _cli_query(args):
    """Handle CLI query command."""
    topic = get_topic(args.topic, prefer_exact=True)
    if not topic:
        print(json.dumps({"error": f"Topic not found: {args.topic}"}))
        return

    findings = get_new_findings(topic["id"], args.since)
    print(json.dumps({"topic": topic["name"], "findings": findings, "count": len(findings)}, default=str))


def _cli_search(args):
    """Handle CLI search command."""
    results = search_findings(args.query, limit=args.limit)
    print(json.dumps({"query": args.query, "results": results, "count": len(results)}, default=str))


def _cli_trending(args):
    """Handle CLI trending command."""
    results = get_trending(args.days)
    print(json.dumps({"trending": results}, default=str))


def _cli_stats(args):
    """Handle CLI stats command."""
    stats = get_stats()
    print(json.dumps(stats, default=str))


def main():
    parser = argparse.ArgumentParser(description="Query the last30days research database")
    sub = parser.add_subparsers(dest="command")

    q = sub.add_parser("query", help="Query findings for a topic")
    q.add_argument("topic", help="Topic name")
    q.add_argument(
        "--since",
        type=_since_cutoff,
        metavar="DURATION",
        help="Non-negative day duration like '7d' or '30d'",
    )
    q.set_defaults(func=_cli_query)

    s = sub.add_parser("search", help="Full-text search across findings")
    s.add_argument("query", help="Search query")
    s.add_argument("--limit", type=int, default=20, help="Max results")
    s.set_defaults(func=_cli_search)

    t = sub.add_parser("trending", help="Show trending topics")
    t.add_argument("--days", type=int, default=7, help="Look back N days")
    t.set_defaults(func=_cli_trending)

    st = sub.add_parser("stats", help="Show database stats")
    st.set_defaults(func=_cli_stats)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    init_db()
    args.func(args)


if __name__ == "__main__":
    main()
