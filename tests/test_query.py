"""Tests for query.py — shared query utilities."""

import unittest

from lib.query import (
    NOISE_WORDS,
    PREFIXES,
    SOCIAL_NOISE,
    VIRAL_NOISE,
    extract_compound_terms,
    extract_core_subject,
    infer_query_intent,
)
from lib.tiktok import expand_tiktok_queries


class TestExtractCoreSubject(unittest.TestCase):
    """Tests for extract_core_subject() with default noise set."""

    def test_strips_what_are_prefix(self):
        self.assertEqual(extract_core_subject("what are the best AI tools"), "ai")

    def test_strips_how_to_prefix(self):
        self.assertEqual(extract_core_subject("how to use cursor IDE"), "cursor ide")

    def test_strips_what_do_people_think(self):
        result = extract_core_subject("what do people think about React Server Components")
        self.assertEqual(result, "react server components")

    def test_preserves_product_name(self):
        self.assertEqual(extract_core_subject("cursor IDE"), "cursor ide")

    def test_strips_trailing_punctuation(self):
        result = extract_core_subject("what is Claude?")
        self.assertFalse(result.endswith("?"))

    def test_empty_string(self):
        self.assertEqual(extract_core_subject(""), "")
        self.assertEqual(extract_core_subject("   "), "")

    def test_second_person_use_prefixes_are_stripped(self):
        self.assertEqual(extract_core_subject("how do you use Cursor"), "cursor")
        self.assertEqual(extract_core_subject("how can I use Cursor"), "cursor")

    def test_bare_how_do_you_and_how_can_i_are_stripped(self):
        self.assertEqual(extract_core_subject("how can I debug docker"), "debug docker")
        self.assertEqual(extract_core_subject("how do you deploy Next.js"), "deploy next.js")

    def test_prefixes_are_ordered_longest_first(self):
        """Prefix stripping stops after the first match, so a shorter prefix
        listed before a longer one it leads would shadow it."""
        for i, shorter in enumerate(PREFIXES):
            for longer in PREFIXES[i + 1:]:
                self.assertFalse(
                    longer.startswith(shorter + " "),
                    f"{shorter!r} is listed before {longer!r} and would shadow it",
                )

    def test_all_noise_returns_original(self):
        # When all words are noise, fall back to original text
        result = extract_core_subject("best latest new")
        self.assertTrue(len(result) > 0)

    def test_only_first_prefix_stripped(self):
        result = extract_core_subject("how to use how to debug", noise=frozenset())
        self.assertEqual(result, "how to debug")


class TestMaxWords(unittest.TestCase):
    """Tests for max_words parameter."""

    def test_max_words_caps_output(self):
        result = extract_core_subject(
            "multi agent reinforcement learning framework distributed training",
            max_words=5,
        )
        self.assertEqual(result, "multi agent reinforcement learning framework")

    def test_max_words_none_no_cap(self):
        result = extract_core_subject("cursor IDE react native components")
        self.assertEqual(result, "cursor ide react native components")

    def test_max_words_strips_trailing_punctuation(self):
        self.assertEqual(extract_core_subject("What is Claude Code?", max_words=5), "claude code")

    def test_trailing_punctuation_does_not_hide_last_noise_word(self):
        result = extract_core_subject("Claude Code best practices?", max_words=5, strip_suffixes=True)
        self.assertEqual(result, "claude code")

    def test_max_words_fallback_on_empty(self):
        # All words filtered + max_words should fall back to original
        result = extract_core_subject("best top latest", max_words=3)
        self.assertTrue(len(result) > 0)


class TestStripSuffixes(unittest.TestCase):
    """Tests for strip_suffixes parameter."""

    def test_strips_best_practices(self):
        result = extract_core_subject(
            "claude code best practices",
            strip_suffixes=True,
            noise=frozenset(),
        )
        self.assertEqual(result, "claude code")

    def test_strips_use_cases(self):
        result = extract_core_subject(
            "react hooks use cases",
            strip_suffixes=True,
            noise=frozenset(),
        )
        self.assertEqual(result, "react hooks")

    def test_no_strip_without_flag(self):
        result = extract_core_subject("claude code best practices", noise=frozenset())
        self.assertEqual(result, "claude code best practices")


class TestCustomNoise(unittest.TestCase):
    """Tests for noise override parameter."""

    def test_custom_noise_keeps_tips(self):
        # YouTube keeps tips/tricks/tutorial — pass a noise set without them
        youtube_noise = frozenset({
            'best', 'top', 'good', 'great', 'awesome', 'killer',
            'latest', 'new', 'news', 'update', 'updates',
            'trending', 'hottest', 'popular', 'viral',
            'practices', 'features',
            'recommendations', 'advice',
            'prompt', 'prompts', 'prompting',
            'methods', 'strategies', 'approaches',
        })
        result = extract_core_subject("best react tips", noise=youtube_noise)
        self.assertIn("tips", result)

    def test_default_noise_removes_tips(self):
        result = extract_core_subject("best react tips")
        self.assertNotIn("tips", result)

    def test_custom_noise_with_max_words(self):
        result = extract_core_subject(
            "OpenClaw release notes",
            noise=frozenset({"release"}),
            max_words=2,
        )
        self.assertEqual(result, "openclaw notes")


class TestNoiseWordsCompleteness(unittest.TestCase):
    """Verify NOISE_WORDS superset covers all platform sets."""

    def test_question_words_present(self):
        for w in ('who', 'why', 'when', 'where', 'does', 'should', 'could', 'would'):
            self.assertIn(w, NOISE_WORDS, f"Missing question word: {w}")

    def test_core_filler_present(self):
        for w in ('the', 'a', 'an', 'is', 'are', 'for', 'with', 'about'):
            self.assertIn(w, NOISE_WORDS)

    def test_research_meta_present(self):
        for w in ('best', 'top', 'latest', 'trending', 'popular'):
            self.assertIn(w, NOISE_WORDS)



class TestSharedAdapterNoiseSets(unittest.TestCase):
    """Pin SOCIAL_NOISE / VIRAL_NOISE so adapters can rely on stable membership.

    Bluesky, Threads, Truth Social use SOCIAL_NOISE.
    TikTok, Instagram, Pinterest use VIRAL_NOISE.
    YouTube extends VIRAL_NOISE with temporal/meta tokens (asserted in its
    own adapter test).
    """

    def test_social_noise_membership(self):
        # Words shared with the historical _BSKY_NOISE / _TS_NOISE / _THREADS_NOISE.
        expected = {
            'best', 'top', 'good', 'great', 'awesome',
            'latest', 'new', 'news', 'update', 'updates',
            'trending', 'hottest', 'popular', 'viral',
            'practices', 'features', 'recommendations', 'advice',
            'or', 'and',
        }
        self.assertEqual(set(SOCIAL_NOISE), expected)

    def test_viral_noise_is_social_superset(self):
        self.assertTrue(SOCIAL_NOISE.issubset(VIRAL_NOISE))
        # The extra words VIRAL adds on top of SOCIAL: the historical
        # tiktok / instagram / pinterest delta.
        delta = VIRAL_NOISE - SOCIAL_NOISE
        self.assertEqual(
            delta,
            {'killer', 'prompt', 'prompts', 'prompting',
             'methods', 'strategies', 'approaches'},
        )

    def test_extract_core_subject_with_social_noise(self):
        # Sanity: a Bluesky-style query strips through SOCIAL_NOISE.
        result = extract_core_subject(
            "best new Claude Code update",
            noise=SOCIAL_NOISE,
        )
        self.assertEqual(result, "claude code")

    def test_extract_core_subject_with_viral_noise(self):
        # Viral set strips 'killer' and the prompt cluster.
        result = extract_core_subject(
            "killer prompting strategies for React",
            noise=VIRAL_NOISE,
        )
        # 'for' is in the default NOISE_WORDS path but VIRAL_NOISE alone
        # doesn't include articles/prepositions; extract_core_subject
        # falls back to original when nothing survives, so allow 'for'.
        self.assertIn("react", result)
        self.assertNotIn("killer", result)
        self.assertNotIn("prompting", result)


class TestInferQueryIntent(unittest.TestCase):
    """Tests for infer_query_intent() — the shared canonical classifier.

    Adapters previously kept five near-duplicate copies with subtle drift
    (reddit added `prediction` and the longest `how_to` regex; youtube had
    a partial extension; instagram and tiktok lagged). Canonical here is
    reddit's superset.
    """

    def test_comparison(self):
        self.assertEqual(infer_query_intent("Claude vs Gemini"), "comparison")
        self.assertEqual(infer_query_intent("difference between X and Y"), "comparison")

    def test_how_to_base(self):
        self.assertEqual(infer_query_intent("how to deploy Kubernetes"), "how_to")
        self.assertEqual(infer_query_intent("install nginx"), "how_to")
        self.assertEqual(infer_query_intent("setup OAuth tutorial"), "how_to")

    def test_how_to_extended_keywords(self):
        # Bare imperatives covered by reddit's extended regex.
        self.assertEqual(infer_query_intent("configure DNS"), "how_to")
        self.assertEqual(infer_query_intent("troubleshoot router"), "how_to")
        self.assertEqual(infer_query_intent("debug python"), "how_to")
        self.assertEqual(infer_query_intent("fix kernel panic"), "how_to")

    def test_opinion(self):
        self.assertEqual(infer_query_intent("thoughts on Claude Code"), "opinion")
        self.assertEqual(infer_query_intent("should I buy a Pixel"), "opinion")

    def test_product(self):
        self.assertEqual(infer_query_intent("best laptop for programming"), "product")
        self.assertEqual(infer_query_intent("Surface pricing"), "product")

    def test_prediction(self):
        self.assertEqual(infer_query_intent("predict the 2028 election"), "prediction")
        self.assertEqual(infer_query_intent("odds Trump wins"), "prediction")
        self.assertEqual(infer_query_intent("forecast Q4 earnings"), "prediction")

    def test_breaking_news_default(self):
        self.assertEqual(infer_query_intent("Kanye West"), "breaking_news")
        self.assertEqual(infer_query_intent("OpenAI"), "breaking_news")


class TestExtractCompoundTerms(unittest.TestCase):
    """Tests for extract_compound_terms()."""

    def test_hyphenated(self):
        terms = extract_compound_terms("multi-agent reinforcement learning")
        self.assertIn("multi-agent", terms)

    def test_title_case(self):
        terms = extract_compound_terms("Claude Code and React Native")
        self.assertTrue(any("Claude Code" in t for t in terms))
        self.assertTrue(any("React Native" in t for t in terms))

    def test_no_compounds(self):
        terms = extract_compound_terms("python tutorial")
        self.assertEqual(len(terms), 0)

    def test_multiple_hyphens(self):
        terms = extract_compound_terms("vc-backed start-up")
        self.assertIn("vc-backed", terms)
        self.assertIn("start-up", terms)

class TestKoreanQueryIntent(unittest.TestCase):
    def test_korean_topics_are_classified(self):
        cases = {
            "Docker 설치 방법": "how_to",
            "도커 설치": "how_to",
            "도커 설치?": "how_to",
            "도커 설치 ？": "how_to",
            "Claude Code 사용법": "how_to",
            "김치찌개 만드는 법": "how_to",
            "Cursor 설정하는법": "how_to",
            "프록시 어떻게 설정하나요": "how_to",
            "리액트 튜토리얼": "how_to",
            "Claude Code와 Codex 비교": "comparison",
            "아이폰과 갤럭시 차이점": "comparison",
            "M4 M5 차이": "comparison",
            "아이폰 17 후기": "opinion",
            "갤럭시 S26 리뷰": "opinion",
            "로봇청소기 사용후기": "opinion",
            "아이폰 17 후기는?": "opinion",
            "노트북후기": "opinion",
            "세탁기후기": "opinion",
            "맥북후기는 어때": "opinion",
            "맥북 프로 살 만한가": "opinion",
            "재택근무 어떻게 생각해": "opinion",
            "아이폰 17 가격": "product",
            "ChatGPT 요금제": "product",
            "갤럭시 S26 스펙": "product",
            "고스펙 노트북": "product",
            "배터리스펙": "product",
            "iOS 27 신기능": "product",
            "ChatGPT 기능은": "product",
            "대선 결과 예측": "prediction",
            "금리 인하 확률": "prediction",
            "반도체 시장 전망": "prediction",
            "삼성전자 파업": "breaking_news",
            # Words that only contain, or only look like, a keyword.
            "비교적 저렴한 노트북": "breaking_news",
            "차이나 모바일 실적": "breaking_news",
            "차이콥스키 공연": "breaking_news",
            "AI 가이드라인 발표": "breaking_news",
            "데이터센터 설치 반대": "breaking_news",
            "플랫폼을 규제하는 법안": "breaking_news",
            "조선 후기 회화전": "breaking_news",
            "남산 전망대 재개장": "breaking_news",
            "확률형 아이템 규제": "breaking_news",
            "빈 살만 한국 방문": "breaking_news",
            "전망 좋은 카페": "breaking_news",
            "기후기술 투자": "breaking_news",
            "노후기반시설 점검": "breaking_news",
            "신라후기 불상 공개": "breaking_news",
            "임신 중후기 운동": "breaking_news",
            "후기 인상주의 전시": "breaking_news",
            "언팩 프리뷰": "breaking_news",
            "역기능 논란": "breaking_news",
            "국제기능올림픽 메달": "breaking_news",
            "스펙트럼 경매": "breaking_news",
            "인스펙션 강화": "breaking_news",
            "리스펙 챌린지": "breaking_news",
            # Same precedence as English: comparison, how_to, opinion, product.
            "가격 비교": "comparison",
            "후기 쓰는 법": "how_to",
            "가격 후기": "opinion",
        }
        for topic, expected in cases.items():
            with self.subTest(topic=topic):
                self.assertEqual(infer_query_intent(topic), expected)

    def test_tiktok_expansion_matches_english_how_to(self):
        queries = expand_tiktok_queries("Docker 설치 방법", "default")
        self.assertTrue(queries[1].endswith(" tutorial OR hack OR tip"))


class TestChineseQueryIntent(unittest.TestCase):
    def test_chinese_topics_are_classified(self):
        cases = {
            "怎么安装 Docker": "how_to",
            "Docker 安装": "how_to",
            "配置代理": "how_to",
            "安装指南": "how_to",
            "如何部署模型": "how_to",
            "Docker 教程": "how_to",
            "对比 Claude Code 和 Codex": "comparison",
            "两者的区别": "comparison",
            "iPhone 评测": "opinion",
            "这款手机值得买吗": "opinion",
            "如何看待 AI 取代程序员": "opinion",
            "哪款手机好": "product",
            "iPhone 价格": "product",
            "MacBook Pro 配置和价格": "product",
            "大选预测": "prediction",
            "最新的比亚迪销量怎么样": "breaking_news",
            "安装包销量": "breaking_news",
            "比较好的手机": "breaking_news",
            "怎么办": "breaking_news",
            # Mixed-language: Chinese how_to outranks Chinese opinion,
            # and an English how_to keyword outranks Chinese opinion.
            "评测 怎么使用 Cursor": "how_to",
            "how to 评测": "how_to",
            "review 评测 of 怎么样": "opinion",
        }
        for topic, expected in cases.items():
            with self.subTest(topic=topic):
                self.assertEqual(infer_query_intent(topic), expected)

    def test_tiktok_expansion_matches_english_how_to(self):
        queries = expand_tiktok_queries("怎么安装 Docker", "default")
        self.assertEqual(queries[1], "怎么安装 docker tutorial OR hack OR tip")

    def test_tiktok_expansion_treats_configuration_and_pricing_as_product(self):
        for topic in (
            "MacBook Pro 配置和价格",
            "MacBook Pro 配置和价格详情",
            "MacBook Pro 配置和 pricing",
            "MacBook Pro pricing 和配置",
            "MacBook Pro 配置、價格",
        ):
            with self.subTest(topic=topic):
                self.assertEqual(infer_query_intent(topic), "product")
                self.assertTrue(
                    expand_tiktok_queries(topic, "default")[1].endswith(" review OR haul OR unboxing")
                )

    def test_tiktok_expansion_keeps_configuration_instructions(self):
        for topic in (
            "配置代理",
            "怎么配置价格告警",
            "如何配置和设置价格",
            "MacBook Pro 配置和价格，配置网络代理",
            "配置网络代理，MacBook Pro pricing 和配置",
        ):
            with self.subTest(topic=topic):
                self.assertEqual(infer_query_intent(topic), "how_to")
                self.assertTrue(
                    expand_tiktok_queries(topic, "default")[1].endswith(" tutorial OR hack OR tip")
                )


if __name__ == "__main__":
    unittest.main()
