"""Tests for the HTML emit renderer."""

from __future__ import annotations

import html
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

import last30days as cli
from lib import html_render, schema


def _report(topic: str, cluster_titles: list[str]) -> schema.Report:
    items: list[schema.SourceItem] = []
    candidates: list[schema.Candidate] = []
    clusters: list[schema.Cluster] = []

    for index, title in enumerate(cluster_titles, start=1):
        item = schema.SourceItem(
            item_id=f"item-{index}",
            source="grounding",
            title=title,
            body=f"Body for {title}",
            url=f"https://example.test/{index}",
            container="example.test",
            published_at="2026-04-20",
            date_confidence="high",
            engagement={"views": index * 100},
            snippet=f"Snippet for {title}",
        )
        candidate = schema.Candidate(
            candidate_id=f"candidate-{index}",
            item_id=item.item_id,
            source="grounding",
            title=title,
            url=item.url,
            snippet=item.snippet,
            subquery_labels=["primary"],
            native_ranks={"primary:grounding": index},
            local_relevance=0.9,
            freshness=80,
            engagement=50,
            source_quality=1.0,
            rrf_score=0.5,
            final_score=90 - index,
            sources=["grounding"],
            source_items=[item],
        )
        cluster = schema.Cluster(
            cluster_id=f"cluster-{index}",
            title=title,
            candidate_ids=[candidate.candidate_id],
            representative_ids=[candidate.candidate_id],
            sources=["grounding"],
            score=90 - index,
        )
        items.append(item)
        candidates.append(candidate)
        clusters.append(cluster)

    return schema.Report(
        topic=topic,
        range_from="2026-03-30",
        range_to="2026-04-29",
        generated_at="2026-04-29T12:00:00+00:00",
        provider_runtime=schema.ProviderRuntime(
            reasoning_provider="local",
            planner_model="mock-planner",
            rerank_model="mock-rerank",
        ),
        query_plan=schema.QueryPlan(
            intent="research",
            freshness_mode="balanced_recent",
            cluster_mode="story",
            raw_topic=topic,
            subqueries=[
                schema.SubQuery(
                    label="primary",
                    search_query=topic,
                    ranking_query=topic,
                    sources=["grounding"],
                )
            ],
            source_weights={"grounding": 1.0},
        ),
        clusters=clusters,
        ranked_candidates=candidates,
        items_by_source={"grounding": items},
        errors_by_source={},
        artifacts={"pre_research_flags_present": True},
    )


def _assert_parses(test_case: unittest.TestCase, html: str) -> None:
    parser = HTMLParser()
    parser.feed(html)
    parser.close()
    test_case.assertIn("</html>", html)


class HtmlRenderSnapshotTests(unittest.TestCase):
    def test_rich_cluster_fixture_snapshot(self):
        rendered = html_render.render_html(
            _report("AI agent frameworks", ["OpenClaw ships containers", "Skills marketplace grows"])
        )
        snapshot_markers = [
            "<!DOCTYPE html>",
            "<title>last30days · AI agent frameworks</title>",
            '<div class="badge"><span class="accent">🌐</span> '
            "last30days · AI agent frameworks · Mar 30 to Apr 29, 2026 · v",
            '<div class="meta">2026-03-30 to 2026-04-29',
            '<div class="engine-footer"><pre>---\n✅ All agents reported back!',
            'Generated 2026-04-29 by /last30days v',
            '<span class="rerun">/last30days AI agent frameworks</span>',
        ]
        for marker in snapshot_markers:
            self.assertIn(marker, rendered)
        self.assertNotIn("EVIDENCE FOR SYNTHESIS", rendered)
        self.assertNotIn("END OF last30days CANONICAL OUTPUT", rendered)

    def test_thin_cluster_fixture_snapshot(self):
        rendered = html_render.render_html(_report("obscure topic", []))
        snapshot_markers = [
            "<title>last30days · obscure topic</title>",
            "no active sources",
            "topic: obscure topic",
        ]
        for marker in snapshot_markers:
            self.assertIn(marker, rendered)

    def test_comparison_mode_snapshot(self):
        reports = [
            ("OpenClaw", _report("OpenClaw", ["Containers"])),
            ("Hermes", _report("Hermes", ["Memory"])),
        ]
        rendered = html_render.render_html_comparison(reports)
        snapshot_markers = [
            "<title>last30days · OpenClaw vs Hermes</title>",
            'comparing 2: OpenClaw, Hermes</div>',
            '<div class="meta">2026-03-30 to 2026-04-29',
            '<span class="rerun">/last30days OpenClaw vs Hermes</span>',
        ]
        for marker in snapshot_markers:
            self.assertIn(marker, rendered)


class HtmlRenderBehaviorTests(unittest.TestCase):
    def test_pipe_in_heading_before_rule_does_not_consume_the_next_table(self):
        synthesis = (
            "## Research | Update\n---\n"
            "| Market | Price |\n| --- | --- |\n| EU | 20 |"
        )
        rendered = html_render.render_html(_report("Markets", ["EU"]), synthesis_md=synthesis)
        self.assertIn("<h2>Research | Update</h2>\n<hr>\n<table>", rendered)
        self.assertIn("<th>Market</th>\n<th>Price</th>", rendered)
        self.assertIn("<td>EU</td>\n<td>20</td>", rendered)
        self.assertNotIn("<td>---</td>", rendered)

    def test_table_separator_must_match_the_header_width(self):
        for separator in ("--- | ---", "--- | --- | --- | ---"):
            with self.subTest(separator=separator):
                rendered = html_render._markdown_to_html(f"Market | Price | Change\n{separator}")
                self.assertNotIn("<table>", rendered)
                self.assertIn("Market | Price | Change", rendered)

    def test_escaped_pipe_in_header_does_not_add_a_column(self):
        rendered = html_render._markdown_to_html("Market \\| Region | Price\n:--- | ---:\nEU | 20")
        self.assertIn("<th>Market | Region</th>\n<th>Price</th>", rendered)

    def test_html_keeps_inner_fences_and_comments_inside_longer_code_blocks(self):
        report = _report("fenced examples", ["Example"])
        for fence in ("````", "~~~"):
            with self.subTest(fence=fence):
                synthesis = (
                    f"{fence}markdown\n"
                    "```python\n# Example\n<!-- This line is part of the example. -->\n"
                    f"```\n{fence}\n\n## After the example"
                )
                rendered = html_render.render_html(report, synthesis_md=synthesis)
                self.assertIn(
                    "<pre><code>```python\n# Example\n"
                    "&lt;!-- This line is part of the example. --&gt;\n```</code></pre>",
                    rendered,
                )
                self.assertIn("<h2>After the example</h2>", rendered)
                self.assertIn('<div class="engine-footer">', rendered)

    def test_html_closes_an_unfinished_long_fence_before_the_engine_footer(self):
        report = _report("fenced examples", ["Example"])
        rendered = html_render.render_html(report, synthesis_md="````text\n```\nExample")
        self.assertIn("<pre><code>```\nExample</code></pre>", rendered)
        self.assertIn('<div class="engine-footer">', rendered)

    def test_prose_label_promotion(self):
        md = html_render._promote_prose_labels("What I learned:")
        rendered = html_render._markdown_to_html(md)
        self.assertIn("<h2>What I learned</h2>", rendered)
        self.assertNotIn("What I learned:", rendered)

    def test_claude_code_list_free_markers_render_as_lists(self):
        # On Claude Code the chat report writes `1\.` and `• ` instead of
        # markdown lists; the export copies that text verbatim.
        md = "KEY PATTERNS:\n1\\. First, per [CNN](https://example.test/a)\n2\\. Second\n\nAsk me:\n• Go deeper\n• Compare"
        rendered = html_render._markdown_to_html(md)
        self.assertIn("<ol>\n<li>First, per", rendered)
        self.assertIn("<li>Second</li>\n</ol>", rendered)
        self.assertIn("<ul>\n<li>Go deeper</li>\n<li>Compare</li>\n</ul>", rendered)
        self.assertNotIn("\\.", rendered)
        self.assertNotIn("•", rendered)

    def test_hard_break_backslashes_from_the_terminal_report_are_dropped(self):
        # In the Claude Code terminal each pseudo-list line but the last ends in
        # a `\\` hard break; the export keeps the lists and drops the backslash.
        md = (
            "KEY PATTERNS from the research:\\\n"
            "1\\. First, per [r/x](https://reddit.com/r/x)\\\n"
            "2\\. Second\n\n"
            "Some things I can help with:\\\n"
            "• Go deeper\\\n"
            "• Compare"
        )
        rendered = html_render._markdown_to_html(md)
        self.assertIn("<p>KEY PATTERNS from the research:</p>", rendered)
        self.assertIn('<li>First, per <a href="https://reddit.com/r/x"', rendered)
        self.assertIn("<li>Second</li>\n</ol>", rendered)
        self.assertIn("<ul>\n<li>Go deeper</li>\n<li>Compare</li>\n</ul>", rendered)
        self.assertNotIn("\\", rendered)

    def test_terminal_patterns_label_with_a_hard_break_still_becomes_a_heading(self):
        synthesis = (
            "What I learned:\\\n"
            "Teams ship agents.\n\n"
            "KEY PATTERNS from the research:\\\n"
            "1\\. First\\\n"
            "2\\. Second"
        )
        rendered = html_render.render_html(
            _report("AI agent frameworks", ["One"]), synthesis_md=synthesis
        )
        self.assertIn("Key patterns from the research</h2>", rendered)
        self.assertIn("What I learned</h2>", rendered)
        self.assertNotIn("KEY PATTERNS from the research:", rendered)

    def test_an_escaped_trailing_backslash_is_kept(self):
        rendered = html_render._markdown_to_html("Path is C:\\\\")
        self.assertIn("\\", rendered)

    def test_escaped_engine_text_renders_without_backslashes(self):
        """`render._escape_markdown_plain_text` output must read as the original text."""
        titles = [
            "Sr. Engineer - Backend (Remote)",
            "[Contract] R&D Lead <EMEA>",
            "C++ `core` *infra* | tools_team",
        ]
        report = _report("Acme", ["One"])
        report.clusters = []
        report.artifacts["hiring_signals"] = {
            "mode": "standard",
            "include": True,
            "signals": [{
                "theme": "infrastructure",
                "evidence": [
                    {"title": title, "url": f"https://example.test/jobs/{index}"}
                    for index, title in enumerate(titles)
                ],
            }],
        }
        rendered = html_render.render_html(report)
        for index, title in enumerate(titles):
            self.assertIn(
                f'<a href="https://example.test/jobs/{index}" rel="noopener noreferrer">'
                f"{html.escape(title)}</a>",
                rendered,
            )

    def test_backslash_escapes_follow_markdown_rules(self):
        for md, expected in (
            (r"\*not bold\*\* and **bold \* star**", "*not bold** and <strong>bold * star</strong>"),
            (r"`a\_b &amp;` and C:\temp", r"<code>a\_b &amp;amp;</code> and C:\temp"),
            (r"\`not code\`", "`not code`"),
            (r"\[not a link](https://example.test)", "[not a link](https://example.test)"),
            ("&lt;script&gt; &copy;", "&lt;script&gt; &amp;copy;"),
        ):
            self.assertEqual(f"<p>{expected}</p>", html_render._markdown_to_html(md))
        link = html_render._markdown_to_html(r"[a](https://example.test/x\_y\)?p=1&amp;q=2)")
        self.assertIn('href="https://example.test/x_y)?p=1&amp;q=2"', link)
        table = html_render._markdown_to_html("| a | b |\n| --- | --- |\n| " + r"x\|y | d\\[e |")
        self.assertIn("<td>x|y</td>\n<td>d\\[e</td>", table)

    def test_escaped_link_scheme_is_still_rejected(self):
        for md in (r"[click](javascript\:alert\(1\))", r"[click](\/\/evil.example)"):
            self.assertNotIn("<a ", html_render._markdown_to_html(md))

    def test_each_story_keeps_its_own_pulled_quote(self):
        md = (
            "**North West takes the stage** - Fans say she sounds like her father.\n"
            '> "Ofc shes literally him😭" 🎵 @haktimel2 on TikTok · 825,451 likes\n'
            "\n"
            "**The album debate** - Reddit is less convinced.\n"
            "\n"
            '> "Internet feelings vs reality." 🟠 u/CappaccinoJay on r/hiphopheads · 1,315 upvotes\n'
        )
        rendered = html_render._markdown_to_html(md)
        self.assertEqual(2, rendered.count("<blockquote>"))
        self.assertIn(
            "<blockquote>&quot;Ofc shes literally him😭&quot; 🎵 @haktimel2 on TikTok · 825,451 likes</blockquote>",
            rendered,
        )
        self.assertIn(
            "<blockquote>&quot;Internet feelings vs reality.&quot; 🟠 u/CappaccinoJay"
            " on r/hiphopheads · 1,315 upvotes</blockquote>",
            rendered,
        )
        first_quote = rendered.index("<blockquote>")
        self.assertLess(rendered.index("North West takes the stage"), first_quote)
        self.assertLess(first_quote, rendered.index("The album debate"))
        self.assertLess(rendered.index("The album debate"), rendered.rindex("<blockquote>"))

    def test_pulled_quote_text_renders_literally(self):
        md = (
            '> "a > b, 5 * 4 | see https://example.test/x?a=1&b=2 <script>" '
            "🟠 u/ada on r/math · 12 upvotes"
        )
        rendered = html_render._markdown_to_html(md)
        self.assertEqual(
            "<blockquote>&quot;a &gt; b, 5 * 4 | see https://example.test/x?a=1&amp;b=2"
            " &lt;script&gt;&quot; 🟠 u/ada on r/math · 12 upvotes</blockquote>",
            rendered.strip(),
        )
        for tag in ("<a ", "<em>", "<table", "<script>"):
            self.assertNotIn(tag, rendered)

    def test_reopened_ordered_lists_keep_numbering(self):
        for separator in ("\n\n", "\n   - detail\n"):
            with self.subTest(separator=separator):
                md = separator.join(("1. First", "2. Second", "3. Third"))
                rendered = html_render._markdown_to_html(md)
                self.assertIn("<ol>\n<li>First</li>", rendered)
                self.assertIn('<ol start="2">\n<li>Second</li>', rendered)
                self.assertIn('<ol start="3">\n<li>Third</li>', rendered)

    def test_escaped_ordered_marker_keeps_numbering(self):
        rendered = html_render._markdown_to_html("1\\. First\n\n2\\. Second")
        self.assertIn('<ol start="2">\n<li>Second</li>', rendered)

    def test_ordered_list_start_normalization_and_length_limit(self):
        for digits, tag in (
            ("0", '<ol start="0">'),
            ("٠٠٧", '<ol start="7">'),
            ("9" * 9, '<ol start="999999999">'),
            ("9" * 10, "<ol>"),
            ("9" * 5000, "<ol>"),
        ):
            with self.subTest(length=len(digits)):
                rendered = html_render._markdown_to_html(f"{digits}. item")
                self.assertEqual(rendered, f"{tag}\n<li>item</li>\n</ol>")

    def test_list_free_markers_inside_code_are_left_alone(self):
        rendered = html_render._markdown_to_html("```\n• keep\n1\\. keep\n```")
        self.assertIn("• keep", rendered)
        self.assertIn("1\\. keep", rendered)

    def test_invitation_strip(self):
        md = "---\nI'm now an expert on OpenClaw. Some things you could ask:\n\nJust ask."
        self.assertNotIn("I'm now an expert", html_render._strip_invitation(md))

    def test_evidence_block_strip(self):
        md = "keep\n<!-- EVIDENCE FOR SYNTHESIS -->\nsecret\n<!-- END EVIDENCE FOR SYNTHESIS -->"
        stripped = html_render._strip_evidence_block(md)
        self.assertIn("keep", stripped)
        self.assertNotIn("EVIDENCE FOR SYNTHESIS", stripped)
        self.assertNotIn("secret", stripped)

    def test_engine_footer_wrapping_preserves_tree(self):
        md = (
            "<!-- PASS-THROUGH FOOTER: emit verbatim. -->\n"
            "✅ All agents reported back!\n"
            "├─ 🔵 X: 2 posts\n"
            "└─ 🌐 Web: 1 result\n"
            "<!-- END PASS-THROUGH FOOTER -->"
        )
        body = html_render._markdown_to_html(md)
        self.assertIn('<div class="engine-footer"><pre>✅ All agents reported back!', body)
        self.assertIn("├─ 🔵 X: 2 posts", body)
        self.assertIn("└─ 🌐 Web: 1 result", body)

    def test_fenced_engine_footer_wrapping_preserves_tree(self):
        md = (
            "```text\n"
            "---\n"
            "✅ All agents reported back!\n"
            "├─ 🔵 X: 2 posts\n"
            "└─ 🌐 Web: 1 result\n"
            "---\n"
            "```"
        )
        body = html_render._markdown_to_html(md)
        self.assertIn('<div class="engine-footer"><pre>---\n✅ All agents reported back!', body)
        self.assertIn("├─ 🔵 X: 2 posts", body)
        self.assertIn("└─ 🌐 Web: 1 result", body)

    def test_fenced_footer_match_does_not_swallow_an_earlier_text_block(self):
        md = (
            "```text\n---\nquoted by the synthesis\n---\n```\n\n"
            "Prose between the blocks.\n\n"
            "```text\n---\n✅ All agents reported back!\n└─ 🌐 Web: 1 result\n---\n```"
        )
        matches = list(html_render.FENCED_ENGINE_FOOTER_PATTERN.finditer(md))
        self.assertEqual(len(matches), 1)
        self.assertNotIn("Prose between the blocks.", matches[0].group(0))
        self.assertNotIn("quoted by the synthesis", matches[0].group(0))

        protected, footers = html_render._protect_engine_footers(md)
        self.assertIn("Prose between the blocks.", protected)
        self.assertEqual(len(footers), 1)

    def test_colophon_contains_topic_and_rerun_command(self):
        rendered = html_render.render_html(_report("AI agent frameworks", []))
        self.assertIn("topic: AI agent frameworks", rendered)
        self.assertIn("/last30days AI agent frameworks", rendered)
        self.assertIn('href="https://github.com/mvanhorn/last30days-skill"', rendered)
        # Ensure publishable digit scrubbing leaves the static attribution link intact
        # while still scrubbing long social post IDs in body content.
        scrubbed = html_render.scrub_publishable_digit_runs(
            rendered + '<a href="https://x.com/user/status/1234567890123456789">post</a>'
        )
        self.assertIn('href="https://github.com/mvanhorn/last30days-skill"', scrubbed)
        self.assertNotIn("1234567890123456789", scrubbed)

    def test_parseability(self):
        _assert_parses(self, html_render.render_html(_report("parse me", ["One"])))

    def test_self_containedness(self):
        rendered = html_render.render_html(_report("self contained", []))
        self.assertNotIn("<script", rendered.lower())
        self.assertEqual(0, rendered.count('rel="stylesheet"'))
        self.assertNotIn("fonts.googleapis.com", rendered)
        self.assertNotIn("fonts.gstatic.com", rendered)
        self.assertNotIn('rel="preconnect"', rendered)

    def test_markdown_links_convert(self):
        rendered = html_render._markdown_to_html("[name](https://example.test/path)")
        self.assertIn(
            '<a href="https://example.test/path" rel="noopener noreferrer">name</a>',
            rendered,
        )

    def test_markdown_links_reject_javascript_scheme(self):
        """A `[label](javascript:...)` link must NOT render as a clickable href.

        The HTML artifact is opened in a browser, so allowing arbitrary URL
        schemes turns synthesized markdown into a stored-XSS surface. External
        sources (Reddit, X, HN, etc.) can plant such links and the LLM may
        carry them through synthesis; the renderer is the last gate.
        """
        for payload in (
            "[click](javascript:alert(1))",
            "[click](JAVASCRIPT:alert(1))",
            "[click](vbscript:alert(1))",
            "[click](file:///etc/passwd)",
        ):
            rendered = html_render._markdown_to_html(payload)
            self.assertNotIn("<a ", rendered, msg=f"payload accepted: {payload}")
            self.assertNotIn("href=", rendered, msg=f"payload accepted: {payload}")
            # The label still surfaces as plain text so context isn't lost.
            self.assertIn("click", rendered, msg=f"label dropped: {payload}")

    def test_markdown_links_reject_data_uri(self):
        rendered = html_render._markdown_to_html(
            "[click](data:text/html,<svg/onload=alert(1)>)"
        )
        self.assertNotIn("<a ", rendered)
        self.assertNotIn("href=", rendered)
        # The label still surfaces as plain text so context isn't lost.
        self.assertIn("click", rendered)

    def test_markdown_links_strip_leading_whitespace_javascript(self):
        """Leading whitespace in the URL must not let a `javascript:` payload
        bypass the scheme check (browsers strip leading whitespace before
        parsing the scheme)."""
        rendered = html_render._markdown_to_html("[click](\tjavascript:alert(1))")
        # `[^)\\s]+` already rejects whitespace inside the URL, so the regex
        # doesn't match and the label is left as plain text. The point of the
        # assertion is to pin that behavior: NO `<a href>` is produced.
        self.assertNotIn("<a ", rendered)
        self.assertNotIn("href=", rendered)

    def test_meta_marker_escapes_payload_through_pipeline(self):
        """A META marker carrying markup must not render as live HTML.

        The marker is exempted from the comment-strip pass and promoted into a
        <div class="meta">. Its text can come from LLM-synthesized content
        derived from untrusted source bodies, so a crafted
        `<!-- META: <img src=x onerror=...> -->` must be escaped, not rendered.
        """
        md = "intro\n\n<!-- META: <img src=x onerror=alert(1)> -->\n\nmore"
        body = html_render._markdown_to_html(md)
        body = html_render._promote_meta_marker(body)
        self.assertNotIn("<img", body)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", body)

    def test_meta_marker_escapes_raw_fallback(self):
        """The raw (unescaped) META fallback path must also escape its payload."""
        body = html_render._promote_meta_marker(
            "<!-- META: <img src=x onerror=alert(1)> -->"
        )
        self.assertNotIn("<img", body)
        self.assertEqual(
            body, '<div class="meta">&lt;img src=x onerror=alert(1)&gt;</div>'
        )

    def test_meta_marker_preserves_plain_text(self):
        """Legitimate date/source-name markers render unchanged (no double-escape)."""
        body = html_render._promote_meta_marker(
            "<!-- META: 2026-01-01 to 2026-01-31 · reddit, x -->"
        )
        self.assertEqual(
            body,
            '<div class="meta">2026-01-01 to 2026-01-31 · reddit, x</div>',
        )

    def test_markdown_links_allow_relative_url(self):
        rendered = html_render._markdown_to_html("[home](/path?x=1#section)")
        self.assertIn(
            '<a href="/path?x=1#section" rel="noopener noreferrer">home</a>',
            rendered,
        )

    def test_markdown_links_allow_mailto(self):
        rendered = html_render._markdown_to_html("[mail](mailto:a@example.com)")
        self.assertIn(
            '<a href="mailto:a@example.com" rel="noopener noreferrer">mail</a>',
            rendered,
        )

    def test_no_file_header_h1(self):
        rendered = html_render.render_html(_report("AI agent frameworks", ["One"]))
        self.assertNotIn("<h1>last30days v", rendered)

    def test_no_safety_note(self):
        rendered = html_render.render_html(_report("AI agent frameworks", ["One"]))
        self.assertNotIn("Safety note", rendered)

    def test_synthesis_md_embedded(self):
        synthesis = "**Test brief** - body content per [@example](https://example.com)"
        rendered = html_render.render_html(
            _report("AI agent frameworks", ["One"]),
            synthesis_md=synthesis,
        )
        self.assertIn("<strong>Test brief</strong> - body content per", rendered)
        self.assertIn(
            '<a href="https://example.com" rel="noopener noreferrer">@example</a>',
            rendered,
        )
        metadata_index = rendered.index('<div class="meta">')
        synthesis_index = rendered.index("<strong>Test brief</strong>")
        footer_index = rendered.index('<div class="engine-footer">')
        self.assertLess(metadata_index, synthesis_index)
        self.assertLess(synthesis_index, footer_index)

    def test_warnings_excluded_from_html_artifact(self):
        """Data quality warnings must NOT appear in the shareable HTML.

        Recipients of a shared HTML brief don't have context to act on
        warnings about pre-flight resolution / engine state. The HTML is the
        artifact; warnings stay in the engine's stderr logs where the
        generator (not the recipient) sees them.
        """
        report = _report("OpenClaw", ["Containers"])
        report.artifacts["pre_research_flags_present"] = False
        report.artifacts["plan_source"] = "deterministic"
        report.warnings.append("Brave quota exhausted")
        rendered = html_render.render_html(report)
        # Warning text variations must all be absent from the artifact.
        self.assertNotIn("Data quality note", rendered)
        self.assertNotIn("Brave quota exhausted", rendered)
        self.assertNotIn("DEGRADED RUN WARNING", rendered)
        self.assertNotIn("Pre-Research Status", rendered)
        # No blockquote at all in mock output - just badge + meta + footer + colophon
        self.assertEqual(0, rendered.count("<blockquote>"))


SUGGESTIONS = (
    "- What is the real story behind the apology letter?\n"
    "- Break down the BULLY tracklist reactions\n"
    "- Compare how Reddit and X are reacting"
)
EXPERT_INVITATIONS = {
    "prompting": (
        "---\nI'm now an expert on product photos for Midjourney. What do you want to make? For example:\n"
        f"{SUGGESTIONS}\n\n"
        "Just describe your vision and I'll write a prompt you can paste straight into Midjourney."
    ),
    "recommendations": f"---\nI'm now an expert on kids skis. Want me to go deeper? For example:\n{SUGGESTIONS}",
    "news": f"---\nI'm now an expert on Kanye West. Some things you could ask:\n{SUGGESTIONS}",
    "general": f"---\nI'm now an expert on Kanye West. Some things I can help with:\n{SUGGESTIONS}",
}
COMPARISON_INVITATION = (
    "I've compared Cursor vs Windsurf using the latest community data. Some things you could ask:\n"
    f"{SUGGESTIONS}"
)
OLD_LINK_LINE = (
    "\n\nI have all the links to the 14 Reddit threads, 22 X posts, and 5 web articles I pulled from. Just ask."
)
REPORT_BODY = (
    "What I learned:\n\n"
    "**The apology letter** - fans are split, per [@example](https://example.com)\n\n"
    "---\n\n"
    "KEY PATTERNS from the research:\n"
    "1. Closing pattern stays in the brief\n\n"
)


def test_citation_url_keeps_balanced_parentheses():
    text = html_render._markdown_to_html(
        "[Paper](https://example.test/wiki/Article_(journal)?lang=en&view=full)."
    )
    assert 'href="https://example.test/wiki/Article_(journal)?lang=en&amp;view=full"' in text
    assert "</a>.</p>" in text


def test_nested_citation_keeps_full_destination_and_following_link():
    rendered = html_render.render_html(
        _report("Paper search", ["One"]),
        synthesis_md=(
            "See [Paper](https://example.test/search?filter=(and(type:paper,year:2026))&view=full). "
            "Then [Index](https://example.test/index)."
        ),
    )
    assert (
        '<p>See <a href="https://example.test/search?filter=(and(type:paper,year:2026))&amp;view=full"'
        ' rel="noopener noreferrer">Paper</a>. '
        'Then <a href="https://example.test/index" rel="noopener noreferrer">Index</a>.</p>'
    ) in rendered


def test_unclosed_citation_leaves_following_link_intact():
    text = html_render._markdown_to_html(
        "[Draft](https://example.test/search?filter=(alpha) then [Index](https://example.test/index)."
    )
    assert (
        "<p>[Draft](https://example.test/search?filter=(alpha) then "
        '<a href="https://example.test/index" rel="noopener noreferrer">Index</a>.</p>'
    ) in text


class InvitationStripTests(unittest.TestCase):
    def test_comparison_invitation_does_not_discard_synthesis_prose(self):
        synthesis = (
            "I've compared the changelogs across both projects.\n\n"
            "## Compatibility details\n\n"
            "Both retain the old API.\n\n"
            + COMPARISON_INVITATION
        )
        rendered = html_render.render_html_comparison(
            [("App A", _report("App A", ["One"])), ("App B", _report("App B", ["Two"]))],
            synthesis_md=synthesis,
        )
        self.assertIn("I&#x27;ve compared the changelogs across both projects.", rendered)
        self.assertIn("<h2>Compatibility details</h2>", rendered)
        self.assertIn("Both retain the old API.", rendered)
        self.assertNotIn("Some things you could ask", rendered)

    def test_old_reports_lose_each_expert_invitation(self):
        for name, invitation in EXPERT_INVITATIONS.items():
            with self.subTest(shape=name):
                stripped = html_render._strip_invitation(REPORT_BODY + invitation + OLD_LINK_LINE)
                self.assertNotIn("I'm now an expert", stripped)
                self.assertNotIn("apology letter?", stripped)
                self.assertNotIn("Just ask.", stripped)
                self.assertIn("Closing pattern stays in the brief", stripped)

    def test_old_comparison_report_loses_its_invitation(self):
        stripped = html_render._strip_invitation(REPORT_BODY + COMPARISON_INVITATION + OLD_LINK_LINE)
        self.assertNotIn("I've compared Cursor vs Windsurf", stripped)
        self.assertNotIn("Just ask.", stripped)
        self.assertIn("Closing pattern stays in the brief", stripped)

    def test_reports_ending_at_the_invitation_lose_each_shape(self):
        shapes = {**EXPERT_INVITATIONS, "comparison": COMPARISON_INVITATION}
        for name, invitation in shapes.items():
            with self.subTest(shape=name):
                stripped = html_render._strip_invitation(REPORT_BODY + invitation + "\n")
                self.assertNotIn("I'm now an expert", stripped)
                self.assertNotIn("I've compared", stripped)
                self.assertNotIn("apology letter?", stripped)
                self.assertNotIn("Just describe your vision", stripped)
                self.assertIn("Closing pattern stays in the brief", stripped)

    def test_body_rule_before_the_invitation_keeps_the_body(self):
        stripped = html_render._strip_invitation(REPORT_BODY + EXPERT_INVITATIONS["general"])
        self.assertEqual(stripped, REPORT_BODY)

    def test_report_ending_at_the_invitation_renders_ending_at_the_footer(self):
        rendered = html_render.render_html(
            _report("Kanye West", ["One"]),
            synthesis_md=REPORT_BODY + EXPERT_INVITATIONS["general"],
        )
        self.assertNotIn("I'm now an expert", rendered)
        self.assertNotIn("apology letter?", rendered)
        self.assertIn("Closing pattern stays in the brief", rendered)
        body = rendered.split('<div class="colophon">', 1)[0].rstrip()
        self.assertIn("All agents reported back!", body)
        self.assertTrue(body.endswith("---</pre></div>"), body[-200:])

    def test_comparison_ending_at_the_invitation_renders_ending_at_the_footer(self):
        rendered = html_render.render_html_comparison(
            [("Cursor", _report("Cursor", ["One"])), ("Windsurf", _report("Windsurf", ["Two"]))],
            synthesis_md=REPORT_BODY + COMPARISON_INVITATION,
        )
        self.assertNotIn("I've compared", rendered)
        self.assertNotIn("apology letter?", rendered)
        self.assertIn("Closing pattern stays in the brief", rendered)
        self.assertIn("All agents reported back!", rendered)

    def test_old_saved_report_renders_without_the_invitation(self):
        rendered = html_render.render_html(
            _report("Kanye West", ["One"]),
            synthesis_md=REPORT_BODY + EXPERT_INVITATIONS["general"] + OLD_LINK_LINE,
        )
        self.assertNotIn("I'm now an expert", rendered)
        self.assertNotIn("Just ask.", rendered)
        self.assertIn("<strong>The apology letter</strong>", rendered)
        self.assertIn("Closing pattern stays in the brief", rendered)
        self.assertIn('<div class="engine-footer">', rendered)


def test_report_blocks_after_a_list_render_outside_the_list():
    result = html_render._markdown_to_html(
        "- First item\nFollow-up prose\n\n1. Ranked result\n🌐 last30days · today"
    )
    assert "</ul>\n<p>Follow-up prose</p>" in result
    assert '</ol>\n<div class="badge">' in result


class HtmlCliIntegrationTests(unittest.TestCase):
    def test_parser_accepts_html_emit(self):
        args = cli.build_parser().parse_args(["AI agents", "--emit=html"])
        self.assertEqual("html", args.emit)

    def test_synthesis_file_cli(self):
        synthesis = "**Test brief** - body content per [@example](https://example.com)"
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tmp:
            tmp.write(synthesis)
            tmp_path = tmp.name
        try:
            args = cli.build_parser().parse_args([
                "OpenClaw",
                "--mock",
                "--emit=html",
                "--synthesis-file",
                tmp_path,
            ])
            rendered = cli.emit_output(
                _report("OpenClaw", ["Containers"]),
                args.emit,
                synthesis_md=cli.read_synthesis_file(args.synthesis_file),
            )
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        self.assertIn("<strong>Test brief</strong> - body content per", rendered)

    def test_save_output_uses_raw_html_extension_and_suffix(self):
        report = _report("AI Agent Frameworks", [])
        with self.subTest("plain"):
            path = cli.compute_save_path_display("/tmp", report.topic, "", "html")
            self.assertTrue(path.endswith("/ai-agent-frameworks-raw-html.html"))
        with self.subTest("suffix"):
            path = cli.compute_save_path_display("/tmp", report.topic, "v3", "html")
            self.assertTrue(path.endswith("/ai-agent-frameworks-raw-html-v3.html"))
        with self.subTest("suffix_traversal_sanitized"):
            # A suffix carrying path separators / parent refs must be sanitized
            # to a flat token so it can never escape the save directory.
            path = cli.compute_save_path_display("/tmp", report.topic, "../../etc", "html")
            self.assertNotIn("..", path)
            self.assertTrue(path.endswith("/ai-agent-frameworks-raw-html-etc.html"))

    def test_save_suffix_cannot_escape_save_directory(self):
        report = _report("AI Agent Frameworks", [])
        with tempfile.TemporaryDirectory() as tmpdir:
            out = cli.save_output(report, "md", tmpdir, suffix="../../ESCAPED")
            # The written file stays inside the intended directory, and the
            # traversal fragment never lands in the filename.
            self.assertEqual(Path(tmpdir).resolve(), out.parent)
            self.assertNotIn("..", out.name)
            self.assertTrue(out.name.startswith("ai-agent-frameworks-raw"))

    def test_discover_save_suffix_cannot_escape_save_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out = cli._save_discovery_output(
                "# discovery\n",
                domain="AI agents",
                emit="md",
                save_dir=tmpdir,
                suffix="../../ESCAPED",
            )
            self.assertEqual(Path(tmpdir).resolve(), out.parent)
            self.assertNotIn("..", out.name)
            self.assertTrue(out.name.startswith("ai-agents-discover-raw"))

    def test_save_output_can_persist_comparison_html(self):
        reports = [
            ("OpenClaw", _report("OpenClaw", ["Containers"])),
            ("Hermes", _report("Hermes", ["Memory"])),
        ]
        rendered = cli.emit_comparison_output(reports, "html")
        with tempfile.TemporaryDirectory() as tmpdir:
            path = cli.save_output(
                reports[0][1],
                "html",
                tmpdir,
                topic_override=cli.comparison_topic(reports),
                rendered_content=rendered,
            )
            self.assertEqual("openclaw-vs-hermes-raw-html.html", path.name)
            saved = path.read_text(encoding="utf-8")
        self.assertIn("last30days · OpenClaw vs Hermes", saved)
        self.assertIn("comparing 2: OpenClaw, Hermes", saved)
        self.assertNotIn("last30days · OpenClaw</title>", saved)

if __name__ == "__main__":
    unittest.main()
