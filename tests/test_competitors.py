"""Tests for scripts/lib/competitors.discover_competitors."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from lib import competitors


def _serp(items: list[tuple[str, str]]) -> list[dict]:
    """Build a minimal SERP items list from (title, snippet) pairs."""
    return [
        {"title": title, "snippet": snippet, "url": "https://example.test/"}
        for title, snippet in items
    ]

OPENAI_SERP = _serp(
    [
        ("OpenAI vs Anthropic vs xAI: which is better?", "xAI and Anthropic now compete directly with OpenAI."),
        ("Top OpenAI alternatives in 2026", "Anthropic, Google Gemini, and xAI are the leading alternatives this year."),
        ("xAI and Anthropic challenge OpenAI dominance", "xAI and Anthropic push Google Gemini hard; xAI keeps shipping."),
        ("Anthropic vs xAI: head to head", "Anthropic and xAI trade punches; Google Gemini is not far behind."),
    ]
)

KANYE_SERP = _serp(
    [
        ("Kanye West vs Drake: the feud explained", "Drake responded to Kanye with a diss track."),
        ("Top rappers of the decade: Kendrick Lamar, Drake, J Cole", "Kendrick Lamar released a new album; Drake toured Europe."),
        ("Drake and Kendrick Lamar trade shots", "J Cole stayed out of the Drake vs Kendrick Lamar feud."),
    ]
)


class CompetitorDiscoveryTests(unittest.TestCase):
    def _run(self, serp: list[dict], topic: str, count: int = 3) -> list[str]:
        config = {"BRAVE_API_KEY": "test-key"}
        with mock.patch.object(
            competitors.grounding, "web_search", return_value=(serp, {})
        ):
            with redirect_stderr(io.StringIO()):
                return competitors.discover_competitors(topic, count, config)

    def test_openai_surfaces_anthropic_and_peers(self):
        results = self._run(OPENAI_SERP, "OpenAI", count=3)
        self.assertEqual(len(results), 3)
        joined = " ".join(results)
        self.assertIn("Anthropic", joined)
        self.assertIn("xAI", joined)
        # Should not surface the topic itself
        self.assertNotIn("OpenAI", results)
        self.assertFalse(
            any("OpenAI" in entity for entity in results),
            f"Topic token leaked into results: {results}",
        )

    def test_kanye_surfaces_rap_peers(self):
        results = self._run(KANYE_SERP, "Kanye West", count=2)
        self.assertEqual(len(results), 2)
        joined = " ".join(results)
        self.assertTrue(
            "Drake" in joined and "Kendrick Lamar" in joined,
            f"Expected Drake and Kendrick Lamar in {results}",
        )

    def test_empty_serp_returns_empty(self):
        results = self._run([], "OpenAI", count=3)
        self.assertEqual(results, [])

    def test_peer_names_only_use_text_from_one_search_field_at_a_time(self):
        rows = [
            {"title": "Anthropic", "snippet": None},
            {"title": None, "snippet": "Mistral AI"},
            {"title": "Cohere", "snippet": "Replicate"},
            {"title": ["Fabricated"], "snippet": {"brand": "Invented"}},
        ]
        self.assertEqual(self._run(rows, "open models", 4),
                         ["Anthropic", "Mistral AI", "Cohere", "Replicate"])

    def test_tied_peers_follow_query_order_across_opposite_completions(self):
        brands = {"competitors": "Atlas Labs", "alternatives": "Beacon Labs", "vs": "Cedar Labs"}

        def search(query, _date_range, _config):
            return _serp([(brands[query.split()[-1]], "")]), {}

        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                def completions(futures):
                    return reversed(list(futures)) if reverse else iter(futures)

                with mock.patch.object(competitors.grounding, "web_search", side_effect=search), \
                     mock.patch.object(competitors, "as_completed", side_effect=completions):
                    peers = competitors.discover_competitors("Cowork", 2, {"BRAVE_API_KEY": "test-key"})
                self.assertEqual(peers, ["Atlas Labs", "Beacon Labs"])

    def test_repeated_publisher_domain_does_not_take_a_second_peer_slot(self):
        row = {"title": "Gamma vs Canva | Gamma.app", "snippet": "Gamma makes slides.",
               "url": "https://www.gamma.app/guides/comparison"}
        self.assertEqual(self._run([row], "presentation tools", 6), ["Gamma", "Canva"])
        repeated_domain = {**row, "snippet": "Gamma.app makes slides."}
        self.assertEqual(self._run([repeated_domain], "presentation tools", 6), ["Gamma", "Canva"])
        # A third-party site can name the domain as a separate entity. On the
        # publisher's own site a domain can also be the only spelling supplied.
        other_site = {**row, "url": "https://independent.com/comparison"}
        domain_only = {**row, "title": "New release | Gamma.app", "snippet": None}
        lower_only = {**domain_only, "snippet": "try gamma for slides."}
        longer_phrase = {**domain_only, "snippet": "see Gamma Labs today."}
        for example in (other_site, domain_only, lower_only, longer_phrase):
            self.assertIn("Gamma.app", self._run([example], "presentation tools", 6))
        short_label = {"title": "New release | X.com", "snippet": "try X for updates.",
                       "url": "https://x.com/blog"}
        self.assertIn("X.com", self._run([short_label], "presentation tools", 6))

    def test_search_topics_cannot_reappear_under_their_publisher_domain(self):
        row = {"title": "Gamma vs Canva | Gamma.design", "snippet": None,
               "url": "https://www.gamma.design/compare"}
        for snippet in (None, "Gamma.design makes slides."):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._run([{**row, "snippet": snippet}], "Gamma", 6), ["Canva"])
        domain_only = {**row, "title": "Canva vs other tools | Gamma.design"}
        self.assertEqual(self._run([domain_only], "Gamma", 6), ["Canva"])
        self.assertIn("Gamma.design", self._run([domain_only], "presentation tools", 6))

    def test_no_backend_returns_empty(self):
        err = io.StringIO()
        with redirect_stderr(err):
            results = competitors.discover_competitors("OpenAI", 3, config={})
        self.assertEqual(results, [])
        self.assertIn("No web search backend", err.getvalue())

    def test_comparison_headline_can_expand_its_own_shorthand(self):
        rows = [
            {"title": "The Best Alternative to Adobe Acrobat: Foxit vs Adobe | Foxit",
             "url": "https://foxit.example/acrobat"},
            {"title": "UPDF vs Adobe Acrobat vs Foxit", "url": "https://editors.example/test"},
        ]
        sparse = self._run(rows[:1], "document editors", 6)
        self.assertIn("Adobe Acrobat", sparse)
        self.assertNotIn("Adobe", sparse)
        self.assertEqual(set(self._run(rows, "document editors", 6)), {"Foxit", "Adobe Acrobat", "UPDF"})
        # A different comparison can use the same spelling for the company itself.
        companies = [
            {"title": "Adobe vs Corel", "url": "https://one.example/companies"},
            {"title": "Corel vs Serif", "url": "https://two.example/companies"},
        ]
        self.assertEqual(set(self._run(rows + companies, "software companies", 6)),
                         {"Foxit", "Adobe Acrobat", "UPDF", "Adobe", "Corel", "Serif"})

    def test_explicit_rename_frees_a_slot_and_preserves_similarly_named_products(self):
        rows = [{"title": "Power BI vs " + name, "url": f"https://site{idx}.example/products"}
                for idx, name in enumerate(("Looker Studio", "Data Studio", "Looker", "Tableau"))]
        self.assertEqual(self._run(rows, "Power BI", 3), ["Looker Studio", "Data Studio", "Looker"])
        notice = {"title": "Looker Studio is now called Data Studio", "url": "https://docs.example/news"}
        self.assertEqual(self._run(rows + [notice], "Power BI", 3), ["Data Studio", "Looker", "Tableau"])

    def test_rename_links_the_main_topics_old_and_new_comparisons(self):
        rows = [
            {"title": "Atlas vs Beacon", "url": "https://first.example/old"},
            {"title": "Beacon vs Birch", "url": "https://third.example/old"},
            {"title": "Nova vs Cedar", "url": "https://second.example/new"},
            {"title": "Cedar vs Fir", "url": "https://fourth.example/new"},
            {"title": "Nova (formerly Atlas)", "url": "https://docs.example/new"},
        ]
        for main in ("Atlas", "Nova"):
            with self.subTest(main=main):
                self.assertEqual(set(self._run(rows, main, 4)), {"Beacon", "Birch", "Cedar", "Fir"})

    def test_rename_claims_require_complete_names_and_consistent_evidence(self):
        rows = [{"title": "Acme vs " + name, "url": f"https://site{i}.example/tools"}
                for i, name in enumerate(("Atlas", "Nova", "Birch", "Atlas Pro"))]
        expected = {"Atlas", "Nova", "Birch", "Atlas Pro"}
        cases = [
            [{"title": "Atlas is now called Nova?"}],
            [{"title": "Atlas was renamed to", "snippet": "Nova"}],
            [{"title": "North Nova (formerly Atlas)"}],
            [{"title": "Nova (formerly Atlas)"}, {"title": "Birch (formerly Atlas)"}],
            [{"title": "Nova (formerly Atlas)"}, {"title": "Atlas (formerly Nova)"}],
        ]
        for notices in cases:
            with self.subTest(notices=notices):
                self.assertEqual(set(self._run(rows + notices, "Acme", 4)), expected)
        history = [{"title": "Atlas was renamed to Nova."}, {"snippet": "Birch (formerly Nova)"}]
        self.assertEqual(set(self._run(rows + history, "Acme", 4)), {"Birch", "Atlas Pro"})

    def test_comparison_titles_distinguish_peers_from_incidental_text(self):
        rows = [
            {"title": "Gamma vs. Canva: Which Tool Fits?", "snippet": "Start with a PDF.",
             "url": "https://gamma.app/compare"},
            {"title": "Gamma VS Pitch (2026)", "snippet": "Start here.",
             "url": "https://slides.example.net/test"},
            {"title": "Options", "snippet": "Not all teams use Prezi for work.",
             "url": "https://office.example.org/presentations"},
            {"title": "Alternatives", "snippet": "Not every class uses Prezi for school.",
             "url": "https://school.example.com/tools"},
            {"title": "Jupiter vs Saturn", "snippet": "", "url": "https://astronomy.example.edu/planets"},
        ]
        self.assertEqual(self._run(rows, "presentation tools", 6), ["Gamma", "Canva", "Pitch", "Prezi"])

    def test_topic_can_connect_comparisons_without_taking_a_peer_slot(self):
        rows = [
            {"title": "Acme vs PDF Expert: Which Editor Wins?", "url": "https://first.example.com/editors"},
            {"title": "Acme versus Power BI versus AWS", "url": "https://second.example.org/editors"},
        ]
        self.assertEqual(self._run(rows, "Acme", 6), ["PDF Expert", "Power BI", "AWS"])

    def test_repeated_links_from_one_host_leave_keyword_discovery_available(self):
        rows = [
            {"title": "Acme vs Beacon", "url": "https://example.com/one"},
            {"title": "Acme vs Cedar", "url": "https://www.example.com/two"},
            {"title": "Trello", "url": "https://another.example.net/tool"},
        ]
        self.assertIn("Trello", self._run(rows, "Acme", 6))

    def test_single_site_comparison_keeps_the_peer_across_separator_spellings(self):
        for title in ("React VS Vue", "Vue Vs React", "React Versus Vue", "React vs. Vue"):
            with self.subTest(title=title):
                self.assertEqual(self._run(_serp([(title, "")]), "React"), ["Vue"])
        self.assertEqual(self._run(_serp([("VS Code VS Cursor", "")]), "VS Code"), ["Cursor"])
        self.assertEqual(self._run(_serp([("Support VS Code", "")]), "VS Code"), [])
        self.assertEqual(self._run(_serp([("VS Code VS Cursor | Support VS Code", "")]), "VS Code"), ["Cursor"])
        self.assertEqual(self._run(_serp([("React VS Vue | VS Code", "")]), "React"), ["Vue", "VS Code"])
        self.assertEqual(self._run(_serp([("Tools for Vue vs React vs Dash", "")]), "React"), ["Vue", "Dash"])

    def test_independent_headline_naming_the_same_pair_confirms_a_comparison(self):
        rows = [
            {"title": "AWS vs Azure vs Google Cloud: The Big Three", "url": "https://builder.example.com/one"},
            {"title": "A directory of AWS, Azure and Google Cloud services",
             "snippet": "Everything is new.", "url": "https://cloud.example.org/two"},
        ]
        self.assertEqual(self._run(rows, "AWS", 6), ["Azure", "Google Cloud"])

    def test_titles_containing_only_the_topic_leave_snippet_peers_available(self):
        rows = [
            {"title": "OpenAI vs OpenAI Labs", "snippet": "try Anthropic today.",
             "url": "https://first.example.com/one"},
            {"title": "OpenAI vs OpenAI Research", "snippet": "try xAI today.",
             "url": "https://second.example.org/two"},
        ]
        self.assertEqual(self._run(rows, "OpenAI", 6), ["Anthropic", "xAI"])

    def test_independently_named_product_can_share_a_word_with_a_category(self):
        rows = [
            {"title": "PDF Expert vs Foxit", "url": "https://first.example.com/editors"},
            {"title": "Adobe Acrobat vs PDF Expert vs UPDF", "url": "https://second.example.org/editors"},
        ]
        self.assertIn("PDF Expert", self._run(rows, "PDF editors", 6))
        self.assertNotIn("PDF Expert", self._run(rows, "PDF Expert", 6))

    def test_repeated_compound_spelling_of_the_topic_is_still_excluded(self):
        rows = [
            {"title": "Diet Coca Cola vs Pepsi", "url": "https://first.example.com/drinks"},
            {"title": "Diet Coca Cola vs Dr Pepper", "url": "https://second.example.org/drinks"},
        ]
        self.assertEqual(self._run(rows, "Coca Cola", 6), ["Pepsi", "Dr Pepper"])

    def test_independent_excerpt_can_confirm_the_pair_in_another_sites_title(self):
        rows = [
            {"title": "Figma vs Penpot vs Sketch: Which App Wins?", "url": "https://first.example.com/design"},
            {"title": "Alternatives", "snippet": "| Penpot | team projects |\n| Sketch | local work |",
             "url": "https://second.example.org/design"},
        ]
        self.assertEqual(self._run(rows, "Figma", 6), ["Penpot", "Sketch"])

    def test_comparison_syntax_and_year_preserve_an_independently_named_acronym(self):
        rows = [
            {"title": "Zed vs Cursor vs VS Code 2026: Which Editor Wins?", "url": "https://first.example.com/editors"},
            {"title": "A guide to Cursor, VS Code and Zed", "url": "https://second.example.org/editors"},
        ]
        self.assertEqual(set(self._run(rows, "code editors", 6)), {"Zed", "Cursor", "VS Code"})

    def test_table_feature_columns_do_not_vote_as_additional_products(self):
        rows = [
            {"title": "Acme vs Beacon", "url": "https://one.example.com/compare"},
            {"title": "Acme vs Cedar", "url": "https://two.example.org/compare"},
            {"title": "Options", "snippet": "| Trello | UI workflows | Open-source plugins |\n| | Trello | Linear |",
             "url": "https://three.example.net/tools"},
            {"title": "Alternatives", "snippet": "| Trello | UI controls | Open-source themes |\n| | Trello | Linear |",
             "url": "https://four.example.edu/tools"},
        ]
        self.assertEqual(self._run(rows, "Acme", 6), ["Beacon", "Cedar", "Trello", "Linear"])

    def test_unrelated_comparison_group_cannot_displace_a_named_topics_peers(self):
        rows = [
            {"title": "Jupiter vs Saturn", "url": "https://one.example.com/astronomy"},
            {"title": "Jupiter vs Neptune", "url": "https://two.example.org/astronomy"},
            {"title": "Acme vs Beacon", "url": "https://three.example.net/tools"},
            {"title": "Beacon vs Cedar", "url": "https://four.example.edu/tools"},
        ]
        self.assertEqual(self._run(rows, "Acme", 3), ["Beacon", "Cedar"])

    def test_single_comparison_naming_the_topic_keeps_unrelated_groups_out(self):
        unrelated = [
            {"title": "Jupiter vs Saturn", "url": "https://one.example.com/planets"},
            {"title": "Jupiter vs Neptune", "url": "https://two.example.org/planets"},
            {"title": "Ruby vs Emerald", "url": "https://three.example.edu/gems"},
        ]
        for url in ("https://four.example.net/tools", ""):
            with self.subTest(url=url):
                direct = {"title": "Acme vs Beacon", "url": url}
                self.assertEqual(self._run([*unrelated, direct], "Acme", 3), ["Beacon"])
                direct = {"title": "React VS Vue", "url": url}
                self.assertEqual(self._run([*unrelated, direct], "React", 3), ["Vue"])

    def test_alternatives_for_an_audience_does_not_name_the_audience_as_a_peer(self):
        rows = [
            {"title": "Acme vs Beacon", "url": "https://one.example.com/compare"},
            {"title": "Acme vs Cedar", "url": "https://two.example.org/compare"},
            {"title": "Acme alternatives for UI design: Trello", "url": "https://three.example.net/tools"},
            {"title": "Acme alternatives for UI teams: Trello", "url": "https://four.example.edu/tools"},
        ]
        self.assertEqual(self._run(rows, "Acme", 6), ["Beacon", "Cedar", "Trello"])

    def test_comparison_chain_reaches_peers_in_reverse_search_order(self):
        rows = [
            {"title": "Cedar vs Delta", "url": "https://one.example.com/compare"},
            {"title": "Beacon vs Cedar", "url": "https://two.example.org/compare"},
            {"title": "Acme vs Beacon", "url": "https://three.example.net/compare"},
            {"title": "Jupiter vs Saturn", "url": "https://four.example.edu/compare"},
            {"title": "Saturn vs Neptune", "url": "https://five.example.com/compare"},
        ]
        self.assertEqual(set(self._run(rows, "Acme", 6)), {"Beacon", "Cedar", "Delta"})

    def test_compared_titles_preserve_independently_supported_snippet_peers(self):
        rows = [
            {"title": "Acme vs Beacon", "snippet": "Try Trello and Orbit. Export in Markdown files.",
             "url": "https://one.example.com/compare"},
            {"title": "Acme vs Cedar", "snippet": "try Trello. Export in Markdown files.",
             "url": "https://two.example.org/compare"},
            {"title": "Acme vs Beacon", "snippet": "try Orbit.",
             "url": "https://www.one.example.com/another"},
        ]
        for excerpt in (rows[1]["snippet"], "Trello.", "Try Trello.", "Trello is another option. Export in Markdown files."):
            with self.subTest(excerpt=excerpt):
                self.assertEqual(self._run([rows[0], {**rows[1], "snippet": excerpt}, rows[2]], "Acme", 6),
                                 ["Beacon", "Cedar", "Trello"])

    def test_feature_instructions_in_independent_excerpts_do_not_nominate_a_peer(self):
        rows = [
            {"title": "Acme vs Beacon", "url": "https://one.example.com/compare"},
            {"title": "Acme vs Cedar", "url": "https://two.example.org/compare"},
        ]
        for excerpt in ("Use PDF for exports.", "Features include Cloud Sync.",
                        "Try Portable Format for exports.", "PDF."):
            with self.subTest(excerpt=excerpt):
                self.assertEqual(self._run([{**row, "snippet": excerpt} for row in rows], "Acme", 6),
                                 ["Beacon", "Cedar"])
        nominated = [{**row, "snippet": "Alternatives include PDF Expert for teams."} for row in rows]
        self.assertEqual(self._run(nominated, "Acme", 6), ["Beacon", "Cedar", "PDF Expert"])

    def test_explicit_excerpt_comparisons_name_peers_on_either_side(self):
        rows = [
            {"title": "Acme vs Beacon", "url": "https://one.example.com/compare"},
            {"title": "Acme vs Cedar", "url": "https://two.example.org/compare"},
        ]
        for comparison in ("Beacon vs Trello.", "Trello versus Beacon.", "Trello compared with Acme.",
                           "Beacon compared to Trello.", "Choose between Beacon and Trello."):
            excerpt = comparison + " PDF vs PNG. Use PDF for exports."
            with self.subTest(comparison=comparison):
                self.assertEqual(self._run([{**row, "snippet": excerpt} for row in rows], "Acme", 6),
                                 ["Beacon", "Cedar", "Trello"])

    def test_backend_error_returns_empty(self):
        config = {"BRAVE_API_KEY": "test-key"}

        def boom(*_args, **_kwargs):
            raise RuntimeError("SERP provider offline")

        err = io.StringIO()
        with mock.patch.object(competitors.grounding, "web_search", side_effect=boom):
            with redirect_stderr(err):
                results = competitors.discover_competitors("OpenAI", 3, config)
        self.assertEqual(results, [])
        self.assertIn("Search failed", err.getvalue())

    def test_topic_tokens_filtered(self):
        """Candidates overlapping topic tokens are rejected."""
        serp = _serp(
            [
                ("Open AI vs Anthropic", "Open AI, Anthropic, and Google lead."),
                ("OpenAI Alternatives: Anthropic", "Anthropic is a competitor to Open AI."),
            ]
        )
        results = self._run(serp, "OpenAI", count=3)
        # "Open AI" shares the "openai" lowercased-concatenation? Actually tokenizer
        # splits "Open AI" into ["open", "ai"]. Topic "OpenAI" tokenizes to ["openai"].
        # They do not overlap at the token level, which is fine — the filter is
        # best-effort. We only assert that bare "OpenAI" is filtered and real
        # competitors still surface.
        self.assertNotIn("OpenAI", results)
        self.assertIn("Anthropic", results)

    def test_deduplicates_case_insensitively(self):
        serp = _serp(
            [
                ("Anthropic vs Gemini", "anthropic is strong."),
                ("ANTHROPIC makes Claude", "Anthropic announced Claude 4."),
            ]
        )
        results = self._run(serp, "OpenAI", count=3)
        # "Anthropic" should appear exactly once (first-seen capitalization wins).
        anthropic_matches = [r for r in results if r.lower() == "anthropic"]
        self.assertEqual(len(anthropic_matches), 1)

    def test_count_one_returns_single(self):
        results = self._run(OPENAI_SERP, "OpenAI", count=1)
        self.assertEqual(len(results), 1)

    def test_stopword_only_candidates_rejected(self):
        serp = _serp(
            [
                ("Top Alternatives", "Best Competitors and Top Tools."),
                ("Free Software Reviews", "Complete Guide to The Options."),
            ]
        )
        results = self._run(serp, "Widget", count=5)
        self.assertEqual(
            results, [],
            f"Stopword-only phrases should not be returned: got {results}",
        )

    def test_count_zero_returns_empty(self):
        results = self._run(OPENAI_SERP, "OpenAI", count=0)
        self.assertEqual(results, [])

    def test_exa_company_search_is_used_even_when_brave_is_the_web_backend(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key"}
        exa_items = [
            {"title": "OpenAI", "url": "https://openai.com/"},
            {"title": "Anthropic | Building reliable AI", "url": "https://www.anthropic.com/"},
            {"title": "Anthropic", "url": "https://www.anthropic.com/about"},
            {"title": "xAI - Grok", "url": "https://x.ai/"},
            {"title": "Google DeepMind", "url": "https://deepmind.google/"},
        ]
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
            return_value=(exa_items, {"label": "exa", "category": "company"}),
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search",
        ) as web:
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors(
                    "OpenAI", 2, config, is_company=True,
                )
        self.assertEqual(results, ["Anthropic", "xAI"])
        exa.assert_called_once()
        web.assert_not_called()
        self.assertIn("OpenAI", exa.call_args.args[0])
        self.assertTrue(exa.call_args.kwargs.get("objective"))

    def test_exa_partial_results_are_filled_from_keyword_serps(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key"}
        exa_items = [
            {"title": "Anthropic", "url": "https://www.anthropic.com/"},
        ]
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
            return_value=(exa_items, {}),
        ), mock.patch.object(
            competitors.grounding, "web_search", return_value=(OPENAI_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors(
                    "OpenAI", 3, config, is_company=True,
                )
        self.assertEqual(results[0], "Anthropic")
        self.assertEqual(len(results), 3)
        self.assertNotIn("OpenAI", results)

    def test_company_and_keyword_results_share_rename_evidence_before_the_peer_limit(self):
        config = {"EXA_API_KEY": "fixture"}
        indexed = [{"title": "Atlas"}, {"title": "Nova (formerly Atlas)"}, {"title": "Beacon"}]
        with mock.patch.object(competitors.grounding, "exa_company_search", return_value=(indexed, {})), \
             mock.patch.object(competitors.grounding, "web_search") as web, redirect_stderr(io.StringIO()):
            self.assertEqual(competitors.discover_competitors("Acme", 2, config, is_company=True),
                             ["Nova", "Beacon"])
            web.assert_not_called()
        keyword = [
            {"title": "Acme vs Nova", "url": "https://one.example/tools"},
            {"title": "Acme vs Cedar", "url": "https://two.example/tools"},
            {"title": "Atlas is now called Nova", "url": "https://docs.example/news"},
        ]
        with mock.patch.object(competitors.grounding, "exa_company_search", return_value=([{"title": "Atlas"}], {})), \
             mock.patch.object(competitors.grounding, "web_search", return_value=(keyword, {})) as web, \
             redirect_stderr(io.StringIO()):
            self.assertEqual(competitors.discover_competitors("Acme", 2, config, is_company=True),
                             ["Nova", "Cedar"])
            self.assertEqual(web.call_count, 3)

    def test_historical_peers_use_dated_rename_evidence_and_skip_the_current_company_index(self):
        config = {"EXA_API_KEY": "fixture"}
        dated = [{"title": "Acme vs " + name, "url": f"https://site{i}.example/tools", "date": "2024-01-10"}
                 for i, name in enumerate(("Atlas", "Nova", "Birch"))]
        for announced, expected in ((None, ["Atlas", "Nova", "Birch"]), ("2024-01-15", ["Nova", "Birch"]),
                                    ("2024-01-16", ["Atlas", "Nova", "Birch"])):
            rows = dated + [{"title": "Atlas is now called Nova", "url": "https://docs.example/news", "date": announced}]
            with self.subTest(announced=announced), mock.patch.object(
                competitors.grounding, "exa_company_search",
            ) as index, mock.patch.object(
                competitors.grounding, "web_search", return_value=(rows, {}),
            ) as web, redirect_stderr(io.StringIO()):
                result = competitors.discover_competitors("Acme", 3, config, is_company=True,
                                                          lookback_days=7, as_of_date="2024-01-15")
                self.assertEqual(result, expected)
                index.assert_not_called()
                self.assertEqual([call.args[1] for call in web.call_args_list], [("2024-01-08", "2024-01-15")] * 3)

    def test_historical_html_fallback_needs_dated_evidence_for_a_peer(self):
        def results(query, _window, _config):
            if query.endswith("alternatives"):
                return [
                    {"title": "Acme vs Undated Peer", "url": "https://html.example/no-date"},
                    {"title": "Acme vs Dated Peer", "url": "https://html.example/then", "date": "2024-01-12"},
                    {"title": "Acme vs Later Peer", "url": "https://html.example/now", "date": "2024-01-16"},
                ], {"label": "keyless"}
            return [{"title": "Acme vs Bounded Peer", "url": "https://search.example/bounded",
                     "metadata": {"date_window_basis": "server_bounds"}}], {"label": "brave"}

        with mock.patch.object(competitors.grounding, "web_search", side_effect=results), redirect_stderr(io.StringIO()):
            peers = competitors.discover_competitors("Acme", 6, {"BRAVE_API_KEY": "fixture"},
                                                     lookback_days=7, as_of_date="2024-01-15")
        self.assertEqual(set(peers), {"Bounded Peer", "Dated Peer"})

    def test_exa_failure_falls_back_to_keyword_serps(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key"}
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
            side_effect=RuntimeError("Exa 400"),
        ), mock.patch.object(
            competitors.grounding, "web_search", return_value=(OPENAI_SERP, {}),
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                results = competitors.discover_competitors(
                    "OpenAI", 2, config, is_company=True,
                )
        self.assertTrue(results)
        self.assertIn("Exa company search failed", err.getvalue())

    def test_brave_only_skips_exa_company_search(self):
        config = {"BRAVE_API_KEY": "brave-key"}
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search", return_value=(OPENAI_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("OpenAI", 2, config)
        exa.assert_not_called()
        self.assertTrue(results)

    def test_non_company_topic_does_not_use_exa_company_index(self):
        config = {"BRAVE_API_KEY": "brave-key", "EXA_API_KEY": "exa-key"}
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search", return_value=(KANYE_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("Kanye West", 2, config)
        exa.assert_not_called()
        joined = " ".join(results)
        self.assertTrue(
            "Drake" in joined and "Kendrick Lamar" in joined,
            f"Expected Drake and Kendrick Lamar in {results}",
        )

    def test_exa_human_site_keeps_keyword_competitor_path(self):
        config = {
            "BRAVE_API_KEY": "brave-key",
            "EXA_API_KEY": "exa-key",
            "_company": {
                "company": "Kanye West",
                "company_site": "https://kanyewest.com/",
                "company_source": "exa",
                "company_peer_discovery": "keyword",
            },
        }
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search", return_value=(KANYE_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("Kanye West", 2, config)
        exa.assert_not_called()
        joined = " ".join(results)
        self.assertTrue(
            "Drake" in joined and "Kendrick Lamar" in joined,
            f"Expected Drake and Kendrick Lamar in {results}",
        )

    def test_company_led_by_person_skips_exa_company_index(self):
        config = {
            "BRAVE_API_KEY": "brave-key",
            "EXA_API_KEY": "exa-key",
            "_company": {
                "company": "Nvidia",
                "company_site": "https://www.nvidia.com/",
                "company_via_person": True,
            },
        }
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search", return_value=(OPENAI_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("Jensen Huang", 2, config)
        exa.assert_not_called()
        self.assertTrue(results)

    def test_exa_non_business_site_keeps_keyword_competitor_path(self):
        config = {
            "BRAVE_API_KEY": "brave-key",
            "EXA_API_KEY": "exa-key",
            "_company": {
                "company": "Python",
                "company_site": "https://python.org/",
                "company_source": "exa",
                "company_peer_discovery": "keyword",
            },
        }
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search", return_value=(OPENAI_SERP, {}),
        ):
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("Python", 2, config)
        exa.assert_not_called()
        self.assertTrue(results)

    def test_exa_food_homonym_keeps_company_competitor_index(self):
        config = {
            "EXA_API_KEY": "exa-key",
            "_company": {
                "company": "Granola",
                "company_site": "https://granola.so/",
                "company_source": "exa",
            },
        }
        exa_items = [
            {"title": "Otter", "url": "https://otter.ai/"},
            {"title": "Fireflies", "url": "https://fireflies.ai/"},
        ]
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
            return_value=(exa_items, {"label": "exa", "category": "company"}),
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search",
        ) as web:
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors("Granola", 2, config)
        exa.assert_called_once()
        web.assert_not_called()
        self.assertEqual(results, ["Otter", "Fireflies"])

    def test_exa_strips_trailing_and_unbalanced_parentheticals(self):
        config = {"EXA_API_KEY": "exa-key"}
        exa_items = [
            {"title": "xPay (YC W24", "url": "https://xpay.example/"},
            {"title": "Adyen (payments)", "url": "https://www.adyen.com/"},
            {"title": "(YC W24)", "url": "https://www.ycombinator.com/"},
            {"title": "Klarna [fintech]", "url": "https://www.klarna.com/"},
            {"title": " [stealth] ", "url": "https://example.test/empty"},
            {"title": "Payoneer - global payments", "url": "https://www.payoneer.com/"},
        ]
        with mock.patch.object(
            competitors.grounding, "exa_company_search",
            return_value=(exa_items, {"label": "exa", "category": "company"}),
        ) as exa, mock.patch.object(
            competitors.grounding, "web_search",
        ) as web:
            with redirect_stderr(io.StringIO()):
                results = competitors.discover_competitors(
                    "Stripe", 4, config, is_company=True,
                )
        self.assertEqual(results, ["xPay", "Adyen", "Klarna", "Payoneer"])
        self.assertFalse(any("(" in name or "[" in name for name in results))
        exa.assert_called_once()
        web.assert_not_called()

class NullSnippetTest(unittest.TestCase):
    def test_null_title_or_snippet_contributes_no_text(self):
        serp = [
            {"title": "Anthropic", "snippet": None, "url": "https://example.test/1"},
            {"title": "Mistral AI", "snippet": None, "url": "https://example.test/2"},
            {"title": "Cohere", "snippet": None, "url": "https://example.test/3"},
        ]
        self.assertEqual(
            competitors._extract_peer_entities(serp, "open models", limit=3),
            ["Anthropic", "Mistral AI", "Cohere"],
        )

    def test_null_title_still_reads_snippet(self):
        serp = [
            {
                "title": None,
                "snippet": "Anthropic and Mistral AI lead the open models space.",
                "url": "https://example.test/1",
            },
            {"title": "Cohere", "snippet": None, "url": "https://example.test/2"},
        ]
        self.assertEqual(
            competitors._extract_peer_entities(serp, "open models", limit=3),
            ["Anthropic", "Mistral AI", "Cohere"],
        )


if __name__ == "__main__":
    unittest.main()
