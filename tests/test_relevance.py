"""Tests for relevance.py — shared relevance scoring."""

import unittest

from lib.relevance import STOPWORDS, SYNONYMS, token_overlap_relevance, tokenize


class TestTokenize(unittest.TestCase):
    """Tests for tokenize()."""

    def test_removes_stopwords(self):
        tokens = tokenize("how to use the AI tools")
        self.assertNotIn("how", tokens)
        self.assertNotIn("to", tokens)
        self.assertNotIn("the", tokens)
        self.assertIn("ai", tokens)
        self.assertIn("tools", tokens)

    def test_lowercases(self):
        tokens = tokenize("Python REACT")
        self.assertIn("python", tokens)
        self.assertIn("react", tokens)

    def test_strips_punctuation(self):
        tokens = tokenize("hello, world!")
        self.assertIn("hello", tokens)
        self.assertIn("world", tokens)

    def test_drops_single_char(self):
        tokens = tokenize("a b c python")
        self.assertNotIn("a", tokens)
        self.assertNotIn("b", tokens)
        self.assertNotIn("c", tokens)
        self.assertIn("python", tokens)

    def test_expands_synonyms(self):
        tokens = tokenize("ai tools")
        self.assertIn("artificial", tokens)
        self.assertIn("intelligence", tokens)

    def test_expands_js_synonym(self):
        tokens = tokenize("js framework")
        self.assertIn("javascript", tokens)

    def test_expands_svelte(self):
        tokens = tokenize("svelte app")
        self.assertIn("sveltejs", tokens)

    def test_expands_vue(self):
        tokens = tokenize("vue components")
        self.assertIn("vuejs", tokens)

    def test_empty_and_all_stopwords(self):
        self.assertEqual(tokenize(""), set())
        self.assertEqual(tokenize("the a an to for how"), set())

    def test_strips_apostrophe_punctuation(self):
        tokens = tokenize("What's new in Claude?")
        self.assertIn("claude", tokens)
        self.assertNotIn("what's", tokens)

    def test_expands_hiphop_synonym(self):
        tokens = tokenize("How to use JS for hip hop apps")
        self.assertIn("hiphop", tokens)


class TestSymbolNames(unittest.TestCase):
    """Names written with symbols (C++, C#, AT&T) count as words."""

    def test_keeps_names_written_with_symbols(self):
        for text, name in (
            ("Why we stayed on C++.", "c++"),
            ("C++26 reflection", "c++"),
            ("学习C++编程", "c++"),
            ("Is C# 14 out?", "c#"),
            ("(F#) for data", "f#"),
            ("AT&T's outage", "at&t"),
            ("R&D budget", "r&d"),
            ("S&P 500", "s&p"),
        ):
            with self.subTest(text=text):
                self.assertIn(name, tokenize(text))

    def test_ignores_symbols_that_do_not_end_a_name(self):
        for text in ("C+++ weird", "libstdc++ docs", "guide/c#intro", "docs#top", "Johnson&Johnson"):
            with self.subTest(text=text):
                self.assertFalse([t for t in tokenize(text) if not t.isalnum()])

    def test_on_topic_post_beats_a_post_matching_only_the_question(self):
        off_topic = "The most recent days have been relevant evidence in my garden"
        for topic, on_topic in (
            ("C++", "Why we stayed on C++"),
            ("C#", "C# 14 extension members in practice"),
            ("AT&T", "AT&T raises prices again"),
            ("R&D", "Chip makers cut R&D budgets"),
        ):
            query = f"What recent evidence from the last 30 days is most relevant to {topic}?"
            with self.subTest(topic=topic):
                self.assertGreater(token_overlap_relevance(query, on_topic), 0.15)
                self.assertLess(token_overlap_relevance(query, off_topic), 0.1)

    def test_q_and_a_alone_is_generic(self):
        self.assertLess(token_overlap_relevance("Claude Code Q&A", "Gardening Q&A"), 0.1)


class TestTokenOverlapRelevance(unittest.TestCase):
    """Tests for token_overlap_relevance()."""

    def test_high_relevance_exact_match(self):
        rel = token_overlap_relevance("claude code", "Claude Code tricks and tips")
        self.assertGreater(rel, 0.7)

    def test_low_relevance_no_match(self):
        rel = token_overlap_relevance("claude code tips", "Best AI tools for coding")
        self.assertLess(rel, 0.5)

    def test_empty_query_returns_neutral(self):
        rel = token_overlap_relevance("", "Some video title")
        self.assertEqual(rel, 0.5)

    def test_floor_at_0_1(self):
        rel = token_overlap_relevance("quantum physics", "cat dancing video")
        self.assertEqual(rel, 0.0)

    def test_full_match_returns_1(self):
        rel = token_overlap_relevance("python tutorial", "Python Tutorial for Beginners")
        self.assertEqual(rel, 1.0)

    def test_partial_match(self):
        rel = token_overlap_relevance("react native tutorial", "React Native Guide")
        self.assertGreater(rel, 0.3)
        self.assertLess(rel, 1.0)

    def test_synonym_boosts_relevance(self):
        # "js" should match "javascript" via synonym expansion
        rel_with_syn = token_overlap_relevance("js framework", "javascript framework comparison")
        rel_without = token_overlap_relevance("python framework", "javascript framework comparison")
        self.assertGreater(rel_with_syn, rel_without)

    def test_stopword_only_query(self):
        rel = token_overlap_relevance("the a is", "some content here")
        self.assertEqual(rel, 0.5)

    def test_generic_only_overlap_stays_below_filter_threshold(self):
        rel = token_overlap_relevance("anthropic odds", "Republican house odds update")
        self.assertLess(rel, 0.3)

    def test_informative_partial_match_stays_above_generic_only(self):
        generic_only = token_overlap_relevance("anthropic odds", "Republican house odds update")
        informative = token_overlap_relevance("anthropic odds", "Anthropic valuation market")
        self.assertGreater(informative, generic_only)

    def test_empty_content_returns_zero(self):
        self.assertEqual(token_overlap_relevance("Claude Code", ""), 0.0)

    def test_rewards_exact_phrase_matches(self):
        phrase_score = token_overlap_relevance(
            "openclaw nanoclaw",
            "A detailed openclaw nanoclaw comparison for agents.",
        )
        partial_score = token_overlap_relevance(
            "openclaw nanoclaw",
            "A detailed openclaw comparison for agents.",
        )
        self.assertGreater(phrase_score, partial_score)


class TestHashtagRelevance(unittest.TestCase):
    """Tests for hashtag-aware relevance (TikTok/Instagram pattern)."""

    def test_hashtag_boost(self):
        rel_no_hash = token_overlap_relevance("claude code", "random video about stuff")
        rel_with_hash = token_overlap_relevance(
            "claude code", "random video about stuff", ["claudecode", "ai"]
        )
        self.assertGreater(rel_with_hash, rel_no_hash)

    def test_concatenated_hashtag_splitting(self):
        for query in ("claude", "code"):
            with self.subTest(query=query):
                rel = token_overlap_relevance(query, "video", ["claudecode"])
                self.assertGreater(rel, 0.5)

    def test_hashtag_substring_in_middle_does_not_match(self):
        # "ai" is inside "mountains" but is not a concatenated-word part of it
        rel = token_overlap_relevance("ai", "video", ["mountains"])
        self.assertEqual(rel, 0.0)

    def test_interior_match_recognizes_word_boundaries_and_joined_queries(self):
        for query, tag, expected in (
            ("claude code", "best_claude_code", 0.93),
            ("OpenAI", "best_OpenAI_tools", 1.0),
            ("ChatGPT", "new_ChatGPT_tips", 1.0),
            ("OpenAI", "bestOpenAITools", 1.0),
            ("ChatGPT", "newChatGPTTips", 1.0),
            ("GitHubCopilot", "dailyGitHubCopilotNews", 1.0),
            ("OpenAI", "bestReopenAITools", 0.0),
            ("OpenAI", "bestOpenAirtime", 0.0),
            ("OpenAI", "İstanbulOpenAITools", 1.0),
            ("ai", "best_OpenAI_tools", 0.47),
            ("ai", "open_ai_tools", 0.47),
            ("ai", "open_mountains_tools", 0.0),
            ("claude", "bestClaudeCode", 1.0),
            ("ai", "openAITools", 0.47),
            ("code claude", "bestClaudeCodeTips", 0.93),
            ("claude code", "bestclaudecode", 0.93),
            ("latest claude code", "bestclaudecodetips", 0.70),
            ("code claude", "bestclaudecodetips", 0.0),
            ("ai tools", "mountains", 0.0),
        ):
            with self.subTest(query=query, tag=tag):
                rel = token_overlap_relevance(query, f"#{tag}", [tag])
                self.assertEqual(rel, expected)

    def test_none_hashtags_same_as_no_hashtags(self):
        rel1 = token_overlap_relevance("test query", "test content", None)
        rel2 = token_overlap_relevance("test query", "test content")
        self.assertEqual(rel1, rel2)

if __name__ == "__main__":
    unittest.main()
