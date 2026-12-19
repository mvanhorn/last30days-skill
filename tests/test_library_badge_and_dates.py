"""Saved-report metadata: badge topics, invalid dates, and summary whitespace.

Covers the Python parser and, when the release binary is built, the Rust
core, which must return the same topic, slug, date and summary for the same
file (#1742, #1791, #1730, #1729).
"""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

import pytest

from lib import brief_capture, library, render, rust_accel

WINDOW = ("2026-11-01", "2026-12-01")


@pytest.mark.parametrize(
    "topic",
    ["US · China trade", "AI · agents · 2026 outlook", "AI", "C#", "Codex vs Cursor"],
)
def test_rendered_badge_topic_round_trips(topic):
    badge = render._render_badge(topic, *WINDOW)[0]

    assert library._parse_badge_line(badge) == (topic, date(2026, 12, 1))


@pytest.mark.parametrize(
    "badge, expected",
    [
        (
            "🌐 last30days · US · China trade · Nov 1 to Dec 1, 2026 · v4.8.1 · cached",
            ("US · China trade", date(2026, 12, 1)),
        ),
        (
            "🌐 last30days · US · China trade · Nov 1 to Dec 1, 2026 · v?",
            ("US · China trade", date(2026, 12, 1)),
        ),
        ("🌐 last30days · Anthropic · Nov 1 to Dec 1, 2026 · v?", ("Anthropic", date(2026, 12, 1))),
        ("🌐 last30days · Nov 1 to Dec 1, 2026 · v4.8.1", ("", date(2026, 12, 1))),
        ("🌐 last30days · rust · v4.8.1", ("rust", None)),
        ("🌐 last30days · Anthropic", ("Anthropic", None)),
        ("🌐 last30days v3.32.0 · synced 2026-11-09", ("", date(2026, 11, 9))),
        # A window whose dates are not on the calendar is still the window.
        ("🌐 last30days · US · China trade · Feb 1 to Feb 30, 2026 · v4.8.1", ("US · China trade", None)),
    ],
)
def test_badge_line_is_read_from_the_right(badge, expected):
    assert library._parse_badge_line(badge) == expected


def test_brief_capture_keeps_the_full_topic_and_slug():
    badge = render._render_badge("US · China trade", *WINDOW)[0]

    topic, slug, published, _version = brief_capture.parse_badge_metadata(
        badge, "Body without a raw footer.", fallback_date=date(2026, 6, 1),
    )

    assert (topic, slug, published) == ("US · China trade", "us-china-trade", date(2026, 12, 1))


def _write(path: Path, text: str, stamp: datetime) -> Path:
    path.write_text(text, encoding="utf-8")
    seconds = stamp.timestamp()
    os.utime(path, (seconds, seconds))
    return path


# Naive local datetimes: the scanner reads mtime in local time, so a UTC
# stamp would land on another day in far-east time zones.
MTIME = datetime(2026, 7, 10, 12, 0)
INVALID_RANGE = "# last30days v4.8.1: AI agents\n\n- Date range: 2026-01-01 to 2026-02-30\n"


def test_invalid_date_range_falls_back_to_the_filename_date(tmp_path):
    _write(tmp_path / "ai-agents-2026-03-04.md", INVALID_RANGE, MTIME)

    entries, notes = library.scan_library(tmp_path, tmp_path / "missing-briefings")

    assert notes == []
    assert [entry.published_date for entry in entries] == [date(2026, 3, 4)]


def test_invalid_date_range_and_filename_fall_back_to_mtime(tmp_path):
    _write(tmp_path / "ai-agents-2026-02-30.md", INVALID_RANGE, MTIME)

    entries, notes = library.scan_library(tmp_path, tmp_path / "missing-briefings")

    assert notes == []
    assert len(entries) == 1
    assert entries[0].topic == "AI agents"
    assert entries[0].published_date == date(2026, 7, 10)


PYTHON_SPACES = [" ", " ", "　", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f"]


@pytest.mark.parametrize("space", PYTHON_SPACES)
def test_evidence_summary_accepts_unicode_whitespace(space):
    content = f"# Topic\n\n{space}- Evidence: Anchored by unicode whitespace.{space}\n"

    assert library._markdown_summary(content) == "Anchored by unicode whitespace."


@pytest.mark.parametrize("space", PYTHON_SPACES)
def test_learned_summary_accepts_unicode_whitespace(space):
    content = (
        f"# Topic\n\nIntroductory paragraph.\n\n## What I learned{space}\n\nLearned paragraph.\n"
    )

    assert library._markdown_summary(content) == "Learned paragraph."


# ---------------------------------------------------------------------------
# Python and Rust read the same file the same way.
# ---------------------------------------------------------------------------

requires_rust = pytest.mark.skipif(
    rust_accel.find_binary() is None, reason="last30days-core release binary not built",
)

PARITY_DOCS = {
    "us-china-brief": (
        "finished-brief",
        "🌐 last30days · US · China trade · Nov 1 to Dec 1, 2026 · v4.8.1\n\nTariffs moved again.\n",
    ),
    "unknown-version-brief": (
        "finished-brief",
        "🌐 last30days · US · China trade · Nov 1 to Dec 1, 2026 · v?\n\nTariffs moved again.\n",
    ),
    "cached-brief": (
        "finished-brief",
        "🌐 last30days · AI · agents · Nov 1 to Dec 1, 2026 · v4.8.1 · cached\n\nAgents shipped.\n",
    ),
    "ai-agents-2026-02-30": ("markdown", INVALID_RANGE),
    "ai-agents-2026-03-04": ("markdown", INVALID_RANGE),
    **{
        f"evidence-{ord(space):04x}": (
            "markdown",
            f"# Topic\n\n{space}- Evidence: Anchored by unicode whitespace.\n",
        )
        for space in PYTHON_SPACES
    },
    **{
        f"learned-{ord(space):04x}": (
            "markdown",
            f"# Topic\n\nIntroductory paragraph.\n\n## What I learned{space}\n\nLearned paragraph.\n",
        )
        for space in PYTHON_SPACES
    },
}


@requires_rust
def test_rust_scan_matches_python_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("LAST30DAYS_ENGINE", "rust")
    paths = {
        stem: (_write(tmp_path / f"{stem}.md", text, MTIME), source_format)
        for stem, (source_format, text) in PARITY_DOCS.items()
    }
    outcomes = rust_accel.scan_markdown_files([
        {
            "path": str(path),
            "stem": stem,
            "source_format": source_format,
            "expected_dev_ino": None,
            "fallback_date": MTIME.date().isoformat(),
        }
        for stem, (path, source_format) in paths.items()
    ])

    assert outcomes is not None
    for (stem, (path, source_format)), outcome in zip(paths.items(), outcomes):
        assert outcome["status"] == "ok", stem
        entry = library.parse_markdown_file(path, source_format=source_format)
        meta = outcome["meta"]
        assert (meta["topic"], meta["slug"], meta["published_date"], meta["summary"]) == (
            entry.topic, entry.slug, entry.published_date.isoformat(), entry.summary,
        ), stem
