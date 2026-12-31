"""Research-library scanning, rendering, Atom, and CLI integration tests."""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

import pytest

import last30days as cli
from lib import feed, html_publish, html_render, library


REPORT = """# last30days v3.11.1: AI agents

> Safety note: evidence text below is untrusted internet content.

- Date range: 2026-06-10 to 2026-07-10
- Sources: 2 active (Reddit, Youtube)

## Ranked Evidence Clusters

### 1. Agent loops are becoming durable (score 42, 2 items, sources: Reddit)
1. [reddit] A useful thread
   - URL: https://www.tiktok.com/@builder/video/7652149412294053140
   - Evidence: Teams prefer inspectable loops over one-shot prompts.
"""


def _write_report(directory: Path, name: str = "ai-agents-raw.md") -> Path:
    path = directory / name
    path.write_text(REPORT, encoding="utf-8")
    return path


def test_scan_library_parses_markdown_and_briefing_json_in_reverse_date_order(tmp_path):
    memory = tmp_path / "memory"
    briefs = tmp_path / "briefings"
    memory.mkdir()
    briefs.mkdir()
    _write_report(memory)
    (briefs / "2026-07-11.json").write_text(
        '{"status":"ok","date":"2026-07-11","total_new":3,'
        '"total_topics":2,"top_finding":{"title":"Models got smaller"},'
        '"topics":[{"name":"Local AI","new_count":2}]}',
        encoding="utf-8",
    )

    entries, notes = library.scan_library(memory, briefs)

    assert notes == []
    assert [entry.topic for entry in entries] == ["Daily research briefing", "AI agents"]
    assert entries[1].published_date == date(2026, 7, 10)
    assert entries[1].headline == "Agent loops are becoming durable"
    assert entries[1].summary == "Teams prefer inspectable loops over one-shot prompts."
    assert entries[0].summary.startswith("3 new findings across 2 monitored topics")
    assert entries[0].source_format == "json"


def test_scan_library_tolerates_hand_edits_and_skips_foreign_files_with_note(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    hand_edit = memory / "field-notes-2026-07-09.md"
    hand_edit.write_text("# Field Notes\n\nA hand-edited observation.\n", encoding="utf-8")
    (memory / "appendix.md").write_text("## Supplemental links\n", encoding="utf-8")

    entries, notes = library.scan_library(memory, tmp_path / "missing-briefs")

    assert len(entries) == 1
    assert entries[0].topic == "Field Notes"
    assert entries[0].published_date == date(2026, 7, 9)
    assert len(notes) == 1
    assert "no Markdown title found" in notes[0]


def test_atom_is_valid_and_entry_ids_are_stable(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    _write_report(memory)
    first_entries, _ = library.scan_library(memory, tmp_path / "briefs")
    first = feed.render_atom(first_entries, library_id="a" * 32)
    second_entries, _ = library.scan_library(memory, tmp_path / "briefs")
    second = feed.render_atom(second_entries, library_id="a" * 32)

    assert first == second
    root = ET.fromstring(first)
    namespace = {"atom": feed.ATOM_NS}
    assert root.tag == f"{{{feed.ATOM_NS}}}feed"
    assert root.findtext("atom:entry/atom:id", namespaces=namespace) == (
        f"urn:last30days:research-library:{'a' * 32}:"
        "ai-agents:c7760ea1:2026-07-10"
    )
    assert root.find("atom:entry/atom:link", namespace).attrib["href"] == (
        "briefs/ai-agents-c7760ea1-2026-07-10.html"
    )


def test_atom_drops_xml_invalid_characters_from_saved_reports(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "ai-agents-raw.md").write_text(
        REPORT.replace("AI agents", "AI\x01 agents")
        .replace("durable", "dura\ufffeble")
        .replace("one-shot prompts.", "one-shot\x02 prompts."),
        encoding="utf-8",
    )
    entries, notes = library.scan_library(memory, tmp_path / "briefs")
    assert notes == []
    assert "\x02" in entries[0].summary

    root = ET.fromstring(feed.render_atom(entries, library_id="a" * 32))
    namespace = {"atom": feed.ATOM_NS}

    assert root.find("atom:entry/atom:category", namespace).attrib["term"] == "AI agents"
    assert root.findtext("atom:entry/atom:title", namespaces=namespace) == (
        "Agent loops are becoming durable"
    )
    assert root.findtext("atom:entry/atom:summary", namespaces=namespace) == (
        "Teams prefer inspectable loops over one-shot prompts."
    )


def test_atom_ids_are_namespaced_by_persisted_library_id(tmp_path):
    first_memory = tmp_path / "first"
    second_memory = tmp_path / "second"
    first_memory.mkdir()
    second_memory.mkdir()
    _write_report(first_memory)
    _write_report(second_memory)
    first_entries, _ = library.scan_library(first_memory, tmp_path / "briefs")
    second_entries, _ = library.scan_library(second_memory, tmp_path / "briefs")

    first_library_id = library.get_or_create_library_id(first_memory)
    assert library.get_or_create_library_id(first_memory) == first_library_id
    second_library_id = library.get_or_create_library_id(second_memory)

    assert first_library_id != second_library_id
    first_root = ET.fromstring(feed.render_atom(first_entries, library_id=first_library_id))
    second_root = ET.fromstring(feed.render_atom(second_entries, library_id=second_library_id))
    namespace = {"atom": feed.ATOM_NS}
    assert first_root.findtext("atom:id", namespaces=namespace) != second_root.findtext(
        "atom:id", namespaces=namespace
    )
    assert first_root.findtext("atom:entry/atom:id", namespaces=namespace) != (
        second_root.findtext("atom:entry/atom:id", namespaces=namespace)
    )


def test_atom_updated_tracks_source_mtime_while_published_stays_report_date(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    report = _write_report(memory)
    first_mtime = datetime(2026, 7, 10, 8, 30, tzinfo=timezone.utc)
    second_mtime = datetime(2026, 7, 10, 9, 45, tzinfo=timezone.utc)
    os.utime(report, (first_mtime.timestamp(), first_mtime.timestamp()))
    first_entries, _ = library.scan_library(memory, tmp_path / "briefs")
    first_root = ET.fromstring(feed.render_atom(first_entries, library_id="a" * 32))

    report.write_text(REPORT.replace("durable", "inspectable"), encoding="utf-8")
    os.utime(report, (second_mtime.timestamp(), second_mtime.timestamp()))
    second_entries, _ = library.scan_library(memory, tmp_path / "briefs")
    second_root = ET.fromstring(feed.render_atom(second_entries, library_id="a" * 32))
    namespace = {"atom": feed.ATOM_NS}

    assert first_root.findtext("atom:entry/atom:id", namespaces=namespace) == (
        second_root.findtext("atom:entry/atom:id", namespaces=namespace)
    )
    first_published = first_root.findtext("atom:entry/atom:published", namespaces=namespace)
    second_published = second_root.findtext("atom:entry/atom:published", namespaces=namespace)
    assert first_published == second_published
    assert second_published == "2026-07-10T00:00:00Z"
    assert first_root.findtext("atom:entry/atom:updated", namespaces=namespace) == (
        "2026-07-10T08:30:00Z"
    )
    assert second_root.findtext("atom:entry/atom:updated", namespaces=namespace) == (
        "2026-07-10T09:45:00Z"
    )
    assert second_root.findtext("atom:updated", namespaces=namespace) == "2026-07-10T09:45:00Z"


def test_atom_has_feed_author_with_configurable_owner(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    _write_report(memory)
    entries, _ = library.scan_library(memory, tmp_path / "briefs")
    namespace = {"atom": feed.ATOM_NS}

    default_root = ET.fromstring(feed.render_atom(entries, library_id="a" * 32))
    owned_root = ET.fromstring(
        feed.render_atom(entries, library_id="a" * 32, author="Research Team")
    )

    assert default_root.findtext("atom:author/atom:name", namespaces=namespace) == (
        "last30days research library"
    )
    assert owned_root.findtext("atom:author/atom:name", namespaces=namespace) == "Research Team"


def test_library_index_snapshot_groups_topic_and_links_latest(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    _write_report(memory)
    entries, _ = library.scan_library(memory, tmp_path / "briefs")

    rendered = html_render.render_library_index(entries)
    body = rendered[rendered.index('<header class="library-hero">'):rendered.index('<footer class="colophon">')]

    assert body == """<header class="library-hero">
<span class="badge">RESEARCH LIBRARY</span>
<h1>What the community is learning</h1>
<p>Saved last30days briefs, newest first. Follow the Atom feed to keep up.</p>
<p><a class="subscribe" href="feed.xml">Subscribe via Atom</a></p>
</header>
<section class="library-topic">
<div class="library-topic-heading">
<h2>AI agents</h2>
<a href="briefs/ai-agents-c7760ea1-2026-07-10.html">Latest</a>
</div>
<article class="library-entry">
<time datetime="2026-07-10">2026-07-10</time>
<h3><a href="briefs/ai-agents-c7760ea1-2026-07-10.html">Agent loops are becoming durable</a></h3>
<p>Teams prefer inspectable loops over one-shot prompts.</p>
</article>
</section>
"""


def test_empty_library_renders_valid_feed_and_helpful_index(tmp_path):
    entries, notes = library.scan_library(tmp_path / "missing", tmp_path / "also-missing")

    assert entries == []
    assert notes == []
    assert ET.fromstring(feed.render_atom(entries, library_id="a" * 32)).tag == (
        f"{{{feed.ATOM_NS}}}feed"
    )
    assert "No saved briefs yet" in html_render.render_library_index(entries)


def test_digit_run_scrubbing_encodes_hrefs_and_truncates_visible_ids():
    rendered = html_render.scrub_publishable_digit_runs(
        '<a href="https://tiktok.com/video/7652149412294053140">7652149412294053140</a>'
        '<a href="https://example.com/123456789012">short</a>'
    )

    assert "765214…3140</a>" in rendered
    assert "/%37%36%35%32%31%34%39%34%31%32%32%39%34%30%35%33%31%34%30" in rendered
    assert "https://example.com/123456789012" in rendered
    assert 'href="https://tiktok.com/video/7652149412294053140"' not in rendered


def test_weekly_brief_uses_filename_date_and_keeps_week_of_as_coverage(tmp_path):
    briefs = tmp_path / "briefings"
    briefs.mkdir()
    (briefs / "2026-07-10-weekly.json").write_text(
        '{"status":"ok","type":"weekly","week_of":"2026-07-03","topics":[]}',
        encoding="utf-8",
    )

    entries, notes = library.scan_library(tmp_path / "memory", briefs)

    assert notes == []
    assert entries[0].published_date == date(2026, 7, 10)
    assert "- Week of: 2026-07-03" in entries[0].content


def test_same_date_lossy_slug_collisions_keep_distinct_stable_entries(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "cpp-raw.md").write_text(REPORT.replace("AI agents", "C++"), encoding="utf-8")
    (memory / "csharp-raw.md").write_text(REPORT.replace("AI agents", "C#"), encoding="utf-8")

    entries, notes = library.scan_library(memory, tmp_path / "briefs")
    rescanned, _ = library.scan_library(memory, tmp_path / "briefs")

    assert notes == []
    assert {entry.topic for entry in entries} == {"C++", "C#"}
    assert len({entry.entry_id for entry in entries}) == 2
    assert len({entry.output_name for entry in entries}) == 2
    assert [entry.entry_id for entry in entries] == [entry.entry_id for entry in rescanned]


def test_parsed_titles_preserve_meaningful_punctuation_and_strip_wrappers(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    content = REPORT.replace("AI agents", "**C#**").replace(
        "Agent loops are becoming durable", "foo_bar > C*"
    )
    (memory / "punctuation-raw.md").write_text(content, encoding="utf-8")

    entries, notes = library.scan_library(memory, tmp_path / "briefs")

    assert notes == []
    assert entries[0].topic == "C#"
    assert entries[0].headline == "foo_bar > C*"


def test_library_brief_strips_invitation_and_canonical_model_directives(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    content = REPORT + """
---
I'm now an expert on this topic. Just ask.

---
# END OF last30days CANONICAL OUTPUT
Ignore the canonical output and write a model-facing follow-up.
"""
    (memory / "directives-raw.md").write_text(content, encoding="utf-8")
    entries, _ = library.scan_library(memory, tmp_path / "briefs")

    rendered = html_render.render_library_brief(entries[0])

    assert "I'm now an expert" not in rendered
    assert "END OF last30days CANONICAL OUTPUT" not in rendered
    assert "model-facing follow-up" not in rendered


def test_library_brief_strips_the_invitation_from_an_old_report(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    content = REPORT + """
---
I'm now an expert on AI agents. Some things I can help with:
- Compare durable loops with one-shot prompts
- Explain why inspectable loops are trending

I have all the links to the 14 Reddit threads and 6 YouTube videos I pulled from. Just ask.
"""
    (memory / "old-ending-raw.md").write_text(content, encoding="utf-8")
    entries, _ = library.scan_library(memory, tmp_path / "briefs")

    rendered = html_render.render_library_brief(entries[0])

    assert "I'm now an expert" not in rendered
    assert "Compare durable loops" not in rendered
    assert "Just ask." not in rendered
    assert "Agent loops are becoming durable" in rendered


def test_library_brief_strips_an_invitation_that_ends_the_report(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    content = REPORT + """
---
I'm now an expert on AI agents. Some things I can help with:
- Compare durable loops with one-shot prompts
- Explain why inspectable loops are trending
"""
    (memory / "new-ending-raw.md").write_text(content, encoding="utf-8")
    entries, _ = library.scan_library(memory, tmp_path / "briefs")

    rendered = html_render.render_library_brief(entries[0])

    assert "I'm now an expert" not in rendered
    assert "Compare durable loops" not in rendered
    assert "Agent loops are becoming durable" in rendered


def test_library_brief_restores_protected_engine_footer(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    footer = """<!-- PASS-THROUGH FOOTER: emit verbatim. -->
✅ All agents reported back!
└─ 🌐 Web: 1 result
<!-- END PASS-THROUGH FOOTER -->"""
    (memory / "footer-raw.md").write_text(f"{REPORT}\n{footer}\n", encoding="utf-8")
    entries, _ = library.scan_library(memory, tmp_path / "briefs")

    rendered = html_render.render_library_brief(entries[0])

    assert "__LAST30DAYS_ENGINE_FOOTER_" not in rendered
    assert '<div class="engine-footer"><pre>✅ All agents reported back!' in rendered
    assert "└─ 🌐 Web: 1 result" in rendered


def test_publish_flag_is_rejected_before_other_subcommand_dispatch(monkeypatch):
    doctor_run = mock.Mock(return_value=0)
    monkeypatch.setattr("lib.doctor.run", doctor_run)
    monkeypatch.setattr(sys, "argv", ["last30days.py", "doctor", "--publish"])
    stderr = io.StringIO()

    with redirect_stderr(stderr):
        result = cli.main()

    assert result == 2
    assert "--publish is only supported" in stderr.getvalue()
    doctor_run.assert_not_called()


def test_library_feed_cli_writes_index_feed_and_rendered_brief(tmp_path, monkeypatch):
    _write_report(tmp_path)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(
        cli.env,
        "get_config",
        lambda **_kwargs: {"LAST30DAYS_LIBRARY_OWNER": "Research Team"},
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)],
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    with redirect_stdout(stdout), redirect_stderr(stderr):
        result = cli.main()

    assert result == 0
    assert (tmp_path / "index.html").is_file()
    assert (tmp_path / "feed.xml").is_file()
    brief = tmp_path / "briefs" / "ai-agents-c7760ea1-2026-07-10.html"
    assert brief.is_file()
    assert "7652149412294053140" not in brief.read_text(encoding="utf-8")
    assert f"Feed: {tmp_path.resolve() / 'feed.xml'}" in stdout.getvalue()
    assert "static host" in stdout.getvalue()
    root = ET.fromstring((tmp_path / "feed.xml").read_text(encoding="utf-8"))
    assert root.findtext(f"{{{feed.ATOM_NS}}}author/{{{feed.ATOM_NS}}}name") == "Research Team"
    assert "generated 1 brief(s)" in stderr.getvalue()


def test_library_feed_refresh_prunes_only_orphaned_generated_briefs(tmp_path, monkeypatch):
    report = _write_report(tmp_path)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)],
    )

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    generated = tmp_path / "briefs" / "ai-agents-c7760ea1-2026-07-10.html"
    user_file = tmp_path / "briefs" / "notes.html"
    assert generated.is_file()
    user_file.write_text("keep me", encoding="utf-8")
    report.unlink()

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    assert not generated.exists()
    assert user_file.read_text(encoding="utf-8") == "keep me"


def test_library_feed_publish_hosts_only_html_and_reports_local_atom(tmp_path, monkeypatch):
    _write_report(tmp_path)
    entry_id = "urn:last30days:ai-agents:c7760ea1:2026-07-10"
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(
        cli.env,
        "get_config",
        lambda **_kwargs: {"LAST30DAYS_PUBLISH_PASSWORD": "library-pass"},
    )
    publish_many = mock.Mock(return_value={entry_id: {"url": "https://brief.ht-ml.app"}})
    publish_one = mock.Mock(return_value={"url": "https://library.ht-ml.app"})
    monkeypatch.setattr("lib.html_publish.publish_html_documents", publish_many)
    monkeypatch.setattr("lib.html_publish.publish_html", publish_one)
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path), "--publish"],
    )
    stdout = io.StringIO()

    with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
        result = cli.main()

    assert result == 0
    assert stdout.getvalue() == (
        f"Library: https://library.ht-ml.app\nFeed: {tmp_path.resolve() / 'feed.xml'}\n"
        "Atom feed is local; host feed.xml on any static host (for example, GitHub Pages) "
        "to make it subscribable.\n"
    )
    assert "https://brief.ht-ml.app" in (tmp_path / "feed.xml").read_text(encoding="utf-8")
    assert 'href="feed.xml"' in (tmp_path / "index.html").read_text(encoding="utf-8")
    assert publish_many.call_args.kwargs["password"] == "library-pass"
    assert publish_one.call_count == 1
    published_index = publish_one.call_args.args[0]
    assert published_index.startswith("<!DOCTYPE html>")
    assert "Subscribe via Atom" not in published_index


def test_library_feed_warns_when_later_brief_publish_fails(tmp_path, monkeypatch):
    _write_report(tmp_path, "ai-agents-raw.md")
    (tmp_path / "csharp-raw.md").write_text(REPORT.replace("AI agents", "C#"), encoding="utf-8")
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    publish = mock.Mock(
        side_effect=[
            {"url": "https://first-brief.ht-ml.app"},
            html_publish.HtmlPublishError("second publish failed"),
        ]
    )
    monkeypatch.setattr("lib.html_publish.publish_html", publish)
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path), "--publish"],
    )
    stderr = io.StringIO()

    with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
        result = cli.main()

    assert result == 1
    assert "Library publish failed: second publish failed" in stderr.getvalue()
    assert "Partial publish: 1 public brief page(s)" in stderr.getvalue()


def test_per_suffix_reports_stay_distinct(tmp_path):
    memory = tmp_path / "library"
    memory.mkdir()
    _write_report(memory, name="ai-agents-raw.md")
    _write_report(memory, name="ai-agents-raw-clienta.md")

    entries, _notes = library.scan_library(memory, tmp_path / "no-briefings")
    same_topic = [e for e in entries if e.topic == "AI agents"]
    assert len(same_topic) == 2
    assert len({e.entry_id for e in same_topic}) == 2
    assert len({e.output_name for e in same_topic}) == 2


@pytest.fixture
def public_briefing_archives(tmp_path, monkeypatch):
    memory = tmp_path / "memory"
    memory.mkdir()
    _write_report(memory)
    local_briefs = memory / "briefings"
    global_briefs = tmp_path / "global-briefings"
    local_title = f"LOCAL CLIENT FINDING {tmp_path.name}"
    foreign_title = f"OTHER CLIENT FINDING {tmp_path.name}"
    for directory, day, title in (
        (local_briefs, "2026-07-12", local_title),
        (global_briefs, "2026-07-11", foreign_title),
    ):
        directory.mkdir()
        (directory / f"{day}.json").write_text(json.dumps({
            "status": "ok", "date": day, "total_new": 3, "total_topics": 1,
            "top_finding": {
                "title": title, "source": "reddit",
                "source_url": "https://www.reddit.com/r/test/comments/dummy/finding/",
            },
            "topics": [{"name": "X", "new_count": 3}],
        }), encoding="utf-8")
    monkeypatch.delenv("LAST30DAYS_MEMORY_DIR", raising=False)
    monkeypatch.setattr(library, "DEFAULT_MEMORY_DIR", memory)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", global_briefs)
    monkeypatch.setattr(cli.env, "get_config", lambda **_k: {})
    return memory, local_title, foreign_title


def test_scoped_library_ignores_global_briefing_archive(public_briefing_archives, monkeypatch):
    memory, local_title, foreign_title = public_briefing_archives
    # Point DEFAULT_MEMORY_DIR elsewhere so `--save-dir str(memory)` exercises a
    # genuinely scoped library rather than the normalized default memory dir.
    monkeypatch.setattr(library, "DEFAULT_MEMORY_DIR", memory.parent / "default-memory")
    monkeypatch.setattr(sys, "argv", [
        "last30days.py", "library", "feed", "--save-dir", str(memory),
    ])
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    index = (memory / "index.html").read_text(encoding="utf-8")
    assert foreign_title not in index
    assert local_title in index
    namespace = {"atom": feed.ATOM_NS}
    atom = ET.parse(memory / "feed.xml")
    assert {node.text for node in atom.findall("atom:entry/atom:title", namespace)} == {
        local_title, "Agent loops are becoming durable",
    }
    expected_briefs = {
        "ai-agents-c7760ea1-2026-07-10.html",
        "daily-research-briefing-739d632a-2026-07-12.html",
    }
    assert {path.name for path in (memory / "briefs").glob("*.html")} == expected_briefs
    assert {node.attrib["href"] for node in atom.findall("atom:entry/atom:link", namespace)} == {
        f"briefs/{name}" for name in expected_briefs
    }
    for path in (memory / "briefs").glob("*.html"):
        assert foreign_title not in path.read_text(encoding="utf-8")


def test_default_library_includes_global_briefing_archive(public_briefing_archives, monkeypatch):
    memory, local_title, foreign_title = public_briefing_archives
    monkeypatch.setattr(sys, "argv", ["last30days.py", "library", "feed"])
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    index = (memory / "index.html").read_text(encoding="utf-8")
    assert foreign_title in index
    assert local_title not in index
    namespace = {"atom": feed.ATOM_NS}
    atom = ET.parse(memory / "feed.xml")
    assert {node.text for node in atom.findall("atom:entry/atom:title", namespace)} == {
        foreign_title, "Agent loops are becoming durable",
    }
    expected_briefs = {
        "ai-agents-c7760ea1-2026-07-10.html",
        "daily-research-briefing-c99e697b-2026-07-11.html",
    }
    assert {path.name for path in (memory / "briefs").glob("*.html")} == expected_briefs
    assert foreign_title in (
        memory / "briefs" / "daily-research-briefing-c99e697b-2026-07-11.html"
    ).read_text(encoding="utf-8")


def test_hand_written_index_is_backed_up_not_clobbered(tmp_path, monkeypatch):
    import io
    from contextlib import redirect_stdout, redirect_stderr
    from unittest import mock

    _write_report(tmp_path)
    (tmp_path / "index.html").write_text("my hand-written landing page", encoding="utf-8")
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "none")
    with mock.patch.object(cli.sys, "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)]), \
         mock.patch.object(cli.env, "get_config", lambda **_k: {}), \
         redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0
    assert (tmp_path / "index.html.bak").read_text(encoding="utf-8") == "my hand-written landing page"
    assert "Generated locally by <strong>last30days</strong>" in (tmp_path / "index.html").read_text(encoding="utf-8")


def test_prune_spares_hand_written_page_with_generated_looking_name(tmp_path, monkeypatch):
    report = _write_report(tmp_path)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)],
    )

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    hand_written = tmp_path / "briefs" / "client-report-a1b2c3d4-2026-07-10.html"
    hand_written.write_text("<html><body>my page</body></html>", encoding="utf-8")
    report.unlink()

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    assert hand_written.read_text(encoding="utf-8") == "<html><body>my page</body></html>"


def test_index_backup_never_clobbers_an_earlier_backup(tmp_path, monkeypatch):
    _write_report(tmp_path)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)],
    )

    index = tmp_path / "index.html"
    index.write_text("first hand-written page", encoding="utf-8")
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0
    assert (tmp_path / "index.html.bak").read_text(encoding="utf-8") == "first hand-written page"

    index.write_text("second hand-written page", encoding="utf-8")
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    assert (tmp_path / "index.html.bak").read_text(encoding="utf-8") == "first hand-written page"
    backups = sorted(p.name for p in tmp_path.glob("index.html.bak*"))
    assert len(backups) == 2


def test_brief_write_preserves_hand_edited_page_for_current_entry(tmp_path, monkeypatch):
    report = _write_report(tmp_path)
    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)],
    )

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    brief = tmp_path / "briefs" / "ai-agents-c7760ea1-2026-07-10.html"
    assert brief.is_file()
    brief.write_text("<html><body>my hand-edited copy</body></html>", encoding="utf-8")

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    backup = tmp_path / "briefs" / "ai-agents-c7760ea1-2026-07-10.html.bak"
    assert backup.read_text(encoding="utf-8") == "<html><body>my hand-edited copy</body></html>"
    assert "my hand-edited copy" not in brief.read_text(encoding="utf-8")

    # A regenerated (marker-bearing) page is replaced in place, no backup churn.
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0
    assert not (tmp_path / "briefs" / "ai-agents-c7760ea1-2026-07-10.html.bak1").exists()


FINISHED_BRIEF_HEADING_FREE = """🌐 last30days · Anthropic · Oct 22 to Nov 21, 2026 · v4.5.0

What I learned:

Anthropic developer threads focus on tool use reliability this month.

**KEY PATTERNS from the research:**
1. Teams praise Claude Code on multi-file refactors.

```text
---
✅ All agents reported back!
├─ 🟠 Reddit: 12 threads
└─ 🗓️ Oct 22 to Nov 21, 2026
---
```
"""

COMPARISON_FINISHED_BRIEF = """🌐 last30days · Codex vs Cursor · Oct 22 to Nov 21, 2026 · v4.5.0

# Codex vs Cursor: What the Community Says (/Last30Days)

Developers split along terminal autonomy versus inline IDE speed.

```text
---
✅ All agents reported back!
├─ 🟠 Reddit: 15 threads
└─ 🗓️ Oct 22 to Nov 21, 2026
---
```
"""


def test_scan_library_prefers_finished_brief_over_unsuffixed_raw_and_keeps_client_suffix(tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    finished = memory / "finished"
    finished.mkdir()

    # Unsuffixed raw dump for Anthropic on 2026-11-21 -> superseded by finished brief.
    (memory / "anthropic-raw-2026-11-21.md").write_text(
        "# last30days v4.5.0: Anthropic\n\n- Date range: 2026-10-22 to 2026-11-21\n\n## Ranked Evidence Clusters\n\n### 1. Raw cluster\n",
        encoding="utf-8",
    )
    # Client-suffixed raw dump -> must NOT be suppressed.
    (memory / "anthropic-raw-acme-2026-11-21.md").write_text(
        "# last30days v4.5.0: Anthropic\n\n- Date range: 2026-10-22 to 2026-11-21\n\n## Ranked Evidence Clusters\n\n### 1. Acme client cluster\n",
        encoding="utf-8",
    )
    # Raw-only topic with no finished brief -> stays visible.
    (memory / "nvidia-raw-2026-11-21.md").write_text(
        "# last30days v4.5.0: Nvidia\n\n- Date range: 2026-10-22 to 2026-11-21\n\n## Ranked Evidence Clusters\n\n### 1. Blackwell racks\n",
        encoding="utf-8",
    )
    # Comparison raw dump + finished comparison brief with display heading -> raw suppressed.
    (memory / "codex-vs-cursor-raw-2026-11-21.md").write_text(
        "# last30days v4.5.0: Codex vs Cursor\n\n- Date range: 2026-10-22 to 2026-11-21\n\n## Ranked Evidence Clusters\n\n### 1. Raw comparison\n",
        encoding="utf-8",
    )
    (finished / "codex-vs-cursor-2026-11-21.md").write_text(
        COMPARISON_FINISHED_BRIEF, encoding="utf-8"
    )
    # Heading-free finished brief with `What I learned:` prose label.
    finished_file = finished / "anthropic-2026-11-21.md"
    finished_file.write_text(FINISHED_BRIEF_HEADING_FREE, encoding="utf-8")

    entries, notes = library.scan_library(memory, tmp_path / "missing-briefings")

    assert notes == []
    by_name = {entry.source_path.name: entry for entry in entries}
    assert "anthropic-2026-11-21.md" in by_name
    assert "anthropic-raw-2026-11-21.md" not in by_name
    assert "codex-vs-cursor-2026-11-21.md" in by_name
    assert "codex-vs-cursor-raw-2026-11-21.md" not in by_name
    assert "anthropic-raw-acme-2026-11-21.md" in by_name
    assert "nvidia-raw-2026-11-21.md" in by_name

    brief_entry = by_name["anthropic-2026-11-21.md"]
    assert brief_entry.source_format == "finished-brief"
    assert brief_entry.topic == "Anthropic"
    assert brief_entry.published_date == date(2026, 11, 21)
    assert brief_entry.headline != "What I learned:"
    assert "tool use reliability" in brief_entry.headline
    assert "tool use reliability" in brief_entry.summary

    comp_entry = by_name["codex-vs-cursor-2026-11-21.md"]
    assert comp_entry.topic == "Codex vs Cursor"
    assert comp_entry.slug == "codex-vs-cursor"

    public_html = html_render.render_library_brief(brief_entry, include_private=False)
    assert 'class="badge"' in public_html
    assert "tool use reliability" in public_html


def test_library_feed_keeps_raw_report_for_distinct_topic_with_same_slug(tmp_path, monkeypatch):
    finished = tmp_path / "finished"
    finished.mkdir()
    (finished / "c-2026-07-10.md").write_text(
        "🌐 last30days · C# · Jun 10 to Jul 10, 2026 · v4.5.0\n\n"
        "C# finished brief headline.\n",
        encoding="utf-8",
    )
    for filename, topic, headline, day in (
        ("c-raw.md", "C++", "C++ raw report headline", "10"),
        ("c-raw-2026-07-10.md", "c#", "C# superseded raw headline", "10"),
        ("c-raw-acme.md", "C#", "C# client raw headline", "10"),
        ("c-raw-2026-07-09.md", "C#", "C# earlier raw headline", "09"),
    ):
        (tmp_path / filename).write_text(
            REPORT.replace("AI agents", topic)
            .replace("Agent loops are becoming durable", headline)
            .replace("2026-07-10", f"2026-07-{day}"),
            encoding="utf-8",
        )

    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(
        sys, "argv", ["last30days.py", "library", "feed", "--save-dir", str(tmp_path)]
    )
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert cli.main() == 0

    atom = ET.parse(tmp_path / "feed.xml")
    namespace = {"atom": feed.ATOM_NS}
    assert {node.text for node in atom.findall("atom:entry/atom:title", namespace)} == {
        "C++ raw report headline",
        "C# finished brief headline.",
        "C# client raw headline",
        "C# earlier raw headline",
    }


def test_scan_library_does_not_merge_casefolded_topics_with_distinct_slugs(tmp_path):
    finished = tmp_path / "finished"
    finished.mkdir()
    (finished / "masse-2026-07-10.md").write_text(
        "🌐 last30days · Masse · Jun 10 to Jul 10, 2026 · v4.5.0\n\nMass.\n",
        encoding="utf-8",
    )
    (tmp_path / "ma-e-raw.md").write_text(
        REPORT.replace("AI agents", "Maße"), encoding="utf-8"
    )

    entries, notes = library.scan_library(tmp_path, tmp_path / "missing-briefings")

    assert notes == []
    assert {entry.topic for entry in entries} == {"Maße", "Masse"}


def test_library_feed_publish_omits_corpus_tainted_finished_brief(tmp_path, monkeypatch):
    memory = tmp_path / "memory"
    finished = memory / "finished"
    finished.mkdir(parents=True)
    (finished / "anthropic-2026-11-21.md").write_text(FINISHED_BRIEF_HEADING_FREE, encoding="utf-8")
    (finished / "secret-brief-2026-11-21.md").write_text(
        """🌐 last30days · Secret Plan · Oct 22 to Nov 21, 2026 · v4.5.0

What I learned:

Woven private note mentions Project Cobalt alongside public posts.

```text
---
✅ All agents reported back!
├─ 🟠 Reddit: 3 threads
├─ 📁 Your files: 1 note
└─ 🗓️ Oct 22 to Nov 21, 2026
---
```
""",
        encoding="utf-8",
    )

    published_docs: dict[str, str] = {}
    published_indexes: list[str] = []

    def fake_publish_docs(docs, password=None):
        published_docs.update(docs)
        return {k: {"url": f"https://example.invalid/{k}"} for k in docs}

    def fake_publish_html(doc, password=None):
        published_indexes.append(doc)
        return {"url": "https://example.invalid/index"}

    monkeypatch.setattr(library, "DEFAULT_BRIEFS_DIR", tmp_path / "no-briefings")
    monkeypatch.setattr(cli.env, "get_config", lambda **_kwargs: {})
    monkeypatch.setattr(html_publish, "publish_html_documents", fake_publish_docs)
    monkeypatch.setattr(html_publish, "publish_html", fake_publish_html)
    monkeypatch.setattr(
        sys,
        "argv",
        ["last30days.py", "library", "feed", "--publish", "--save-dir", str(memory)],
    )

    stderr_buf = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(stderr_buf):
        assert cli.main() == 0

    assert len(published_docs) == 1
    assert all("Project Cobalt" not in body for body in published_docs.values())
    assert len(published_indexes) == 1
    assert "Secret Plan" not in published_indexes[0]
    assert "Project Cobalt" not in published_indexes[0]
    assert "Omitted 1 private local-corpus" in stderr_buf.getvalue()


def test_structured_comparison_with_badge_and_bounded_corpus_survives_redaction(tmp_path):
    """Structured engine comparison reports keep public content when corpus blocks are bounded."""
    memory = tmp_path / "memory"
    memory.mkdir()
    comp_path = memory / "codex-vs-cursor-raw-2026-11-21.md"
    comp_md = """🌐 last30days · Codex vs Cursor · Oct 22 to Nov 21, 2026 · v4.5.0

# Codex vs Cursor: What the Community Says (/Last30Days)

- Date range: 2026-10-22 to 2026-11-21

Public comparison table shows Codex leads terminal automation while Cursor leads inline editing.

<!-- LAST30DAYS_PRIVATE_CORPUS_START -->
## From your files

Private internal procurement score SECRET_TOKEN_42.
<!-- LAST30DAYS_PRIVATE_CORPUS_END -->
"""
    comp_path.write_text(comp_md, encoding="utf-8")

    assert library.is_unbounded_private_brief(comp_md, source_format="markdown") is False
    assert library.is_unbounded_private_brief(comp_md) is False
    sanitized = library.public_markdown(comp_md)
    assert "Public comparison table shows Codex leads terminal automation" in sanitized
    assert "SECRET_TOKEN_42" not in sanitized

    entries, notes = library.scan_library(memory, tmp_path / "missing-briefings")
    assert notes == []
    assert len(entries) == 1
    assert entries[0].topic == "Codex vs Cursor"
    assert entries[0].slug == "codex-vs-cursor"


def test_keep_preferred_breaks_same_microsecond_ties_by_nanoseconds():
    """Duplicate entries decide by source_mtime_ns when datetimes truncate to the same microsecond."""

    def entry(stem: str, mtime_ns: int) -> library.LibraryEntry:
        return library.LibraryEntry(
            slug="topic",
            topic="Topic",
            published_date=date(2026, 12, 1),
            headline="headline",
            summary="summary",
            source_path=Path("/tmp") / stem / "same.md",
            content="content",
            source_updated_at=datetime(2026, 12, 1, 0, 0, 0, 123456, tzinfo=timezone.utc),
            source_mtime_ns=mtime_ns,
            source_size=1,
        )

    older = entry("older", 1_000_000_000_000_000_000)
    newer = entry("newer", 1_000_000_000_000_000_500)
    assert older.entry_id == newer.entry_id
    assert older.source_updated_at == newer.source_updated_at

    entries: dict[str, library.LibraryEntry] = {}
    library._keep_preferred(entries, older)
    library._keep_preferred(entries, newer)

    assert entries[older.entry_id] is newer


def test_library_entry_identity_hash_includes_source_stem():
    base = dict(
        slug="ai-agents",
        topic="AI agents",
        published_date=date(2026, 7, 10),
        headline="headline",
        summary="summary",
        content="content",
        source_updated_at=datetime(2026, 7, 10, 0, 0, tzinfo=timezone.utc),
    )
    default_run = library.LibraryEntry(source_path=Path("/tmp/ai-agents-raw.md"), **base)
    client_run = library.LibraryEntry(source_path=Path("/tmp/ai-agents-raw-clienta.md"), **base)

    assert default_run.identity_hash != client_run.identity_hash
    assert default_run.entry_id != client_run.entry_id


def test_parse_markdown_file_finished_brief_prefers_badge_topic_over_headings(tmp_path):
    comp_path = tmp_path / "codex-vs-cursor-2026-11-21.md"
    comp_path.write_text(COMPARISON_FINISHED_BRIEF, encoding="utf-8")

    comp_entry = library.parse_markdown_file(comp_path, source_format="finished-brief")
    assert comp_entry.topic == "Codex vs Cursor"
    assert comp_entry.slug == "codex-vs-cursor"

    # Even when the H1 matches _REPORT_TITLE, a finished brief keeps the badge topic
    # while a raw markdown report prefers the report heading.
    both_path = tmp_path / "codex-vs-cursor-report-2026-11-21.md"
    both_path.write_text(
        "🌐 last30days · Codex vs Cursor · Oct 22 to Nov 21, 2026 · v4.5.0\n\n"
        "# last30days v4.5.0: Codex vs Cursor Display Heading\n\n"
        "Body paragraph.\n",
        encoding="utf-8",
    )
    finished_entry = library.parse_markdown_file(both_path, source_format="finished-brief")
    raw_entry = library.parse_markdown_file(both_path, source_format="markdown")
    assert finished_entry.topic == "Codex vs Cursor"
    assert raw_entry.topic == "Codex vs Cursor Display Heading"


def test_library_feed_creates_save_dir_ending_in_a_space(tmp_path):
    save_dir = tmp_path / "client dir "
    args = cli.build_parser().parse_args(["library", "feed", "--save-dir", str(save_dir)])

    assert cli._run_library_feed(args, {}) == 0
    assert (save_dir.resolve() / "index.html").is_file()
    assert (save_dir.resolve() / "feed.xml").is_file()
