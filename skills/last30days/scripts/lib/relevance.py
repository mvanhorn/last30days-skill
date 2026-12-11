"""Shared token-overlap relevance scoring for search result ranking.

The score is intentionally query-centric:
- exact phrase matches should score very high
- partial matches should pay a meaningful penalty
- matches on generic words alone ("odds", "review") should not pass as relevant
"""

import re
from itertools import pairwise
from typing import List, Optional, Set

from . import cjk

# Stopwords for relevance computation (common English words that dilute token overlap)
STOPWORDS = frozenset({
    'the', 'a', 'an', 'to', 'for', 'how', 'is', 'in', 'of', 'on',
    'and', 'with', 'from', 'by', 'at', 'this', 'that', 'it', 'my',
    'your', 'i', 'me', 'we', 'you', 'what', 'are', 'do', 'can',
    'its', 'be', 'or', 'not', 'no', 'so', 'if', 'but', 'about',
    'all', 'just', 'get', 'has', 'have', 'was', 'will',
    # Hebrew function words / prepositions / conjunctions
    'את', 'של', 'על', 'עם', 'אל', 'כי', 'לא', 'הוא', 'היא', 'הם',
    'הן', 'אנו', 'אנחנו', 'זה', 'זו', 'זאת', 'כל', 'יש', 'אין',
    'כבר', 'רק', 'גם', 'כן', 'אם', 'או', 'אבל', 'כך', 'מה', 'מי',
    'איך', 'למה', 'כמה', 'היה', 'הייתה', 'היו', 'יהיה', 'יהיו',
    # Hebrew definite article / prefixes appearing as standalone tokens after split
    'ה', 'ב', 'ל', 'מ', 'כ', 'ו', 'ש',
}) | cjk.CHINESE_STOPWORDS

# Shared relevance-ranking thresholds for the Reddit pipelines (keyed + keyless).
# Single source of truth so both paths apply identical thresholds to the same
# query. RELEVANCE_FLOOR: posts below this are off-topic; the zero-overlap tail is
# dropped when anything relevant remains. MIN_ON_TOPIC: how many posts must clear
# the soft floor before it is applied wholesale.
RELEVANCE_FLOOR = 0.1
MIN_ON_TOPIC = 5
# Generic-only matches (only LOW_SIGNAL_QUERY_TOKENS overlapped) must sit
# strictly below RELEVANCE_FLOOR so off-topic hits cannot clear any relevance gate.
GENERIC_ONLY_CAP = round(RELEVANCE_FLOOR - 0.01, 2)


# Synonym groups for relevance scoring (bidirectional expansion)
# Superset of all platform-specific synonym dicts
SYNONYMS = {
    'hip': {'rap', 'hiphop'},
    'hop': {'rap', 'hiphop'},
    'rap': {'hip', 'hop', 'hiphop'},
    'hiphop': {'rap', 'hip', 'hop'},
    'js': {'javascript'},
    'javascript': {'js'},
    'ts': {'typescript'},
    'typescript': {'ts'},
    'ai': {'artificial', 'intelligence'},
    'ml': {'machine', 'learning'},
    'react': {'reactjs'},
    'reactjs': {'react'},
    'svelte': {'sveltejs'},
    'sveltejs': {'svelte'},
    'vue': {'vuejs'},
    'vuejs': {'vue'},
}

# Generic query words that should not carry relevance on their own.
# They still help when paired with stronger entity/topic matches.
#
# The second group is scaffolding emitted by planner's ranking-query templates
# ("What recent evidence from the last 30 days is most relevant to X?" and its
# siblings). Those words are not the topic, but every one of them was being
# counted as an informative query token, which capped achievable coverage at the
# topic's share of the query and demoted on-topic posts. Kept here rather than
# stripped in the planner so any caller building a similar natural-language
# ranking query gets the same treatment.
#
# Domain nouns from those same templates (production, market, workflows,
# experience, signals, ...) are deliberately absent: they can legitimately be a
# user's topic, and demoting them globally would hurt every source.
# tests/test_ranking_query_scaffolding.py pins that split.
LOW_SIGNAL_QUERY_TOKENS = frozenset({
    'advice', 'animation', 'animations', 'best', 'chance', 'chances',
    'code', 'compare', 'comparison', 'differences', 'explain', 'guide',
    'guides', 'how', 'latest', 'news', 'odds', 'opinion', 'opinions',
    'prediction', 'predictions', 'probability', 'probabilities', 'prompt',
    'prompting', 'prompts', 'rate', 'review', 'reviews', 'thoughts',
    'tip', 'tips', 'tutorial', 'tutorials', 'update', 'updates', 'use',
    'using', 'versus', 'vs', 'worth',
    # planner ranking-query scaffolding
    '30', 'current', 'days', 'describing', 'especially', 'evidence', 'exist',
    'follow', 'hands', 'last', 'matter', 'most', 'new', 'people', 'real',
    'recent', 'relevant', 'running', 'up', 'world',
})


def tokenize(text: str) -> Set[str]:
    """Lowercase, strip punctuation, remove stopwords, drop single-char tokens.

    Expands tokens with synonyms for better cross-domain matching.

    Chinese text is segmented via cjk.segment (jieba or character bigrams) so
    overlap scoring works on Chinese sources; ASCII text keeps the original
    whitespace path.
    """
    words = cjk.segment(text)
    tokens = {w for w in words if w not in STOPWORDS and len(w) > 1}
    expanded = set(tokens)
    for t in tokens:
        if t in SYNONYMS:
            expanded.update(SYNONYMS[t])
    return expanded


def _normalize_phrase(text: str) -> str:
    """Normalize text for phrase containment checks."""
    return ' '.join(re.sub(r'[^\w\s]', ' ', text.lower()).split())


class PreparedQuery:
    """Precomputed query shape reused across items in a stream.

    Built once per ranking_query; reused by token_overlap_relevance so the
    per-item normalize/score loops don't re-tokenize the same query N times.
    """

    __slots__ = ("raw", "q_tokens", "informative_q_tokens", "normalized_phrase")

    def __init__(self, query: str) -> None:
        self.raw = query
        self.q_tokens = tokenize(query)
        informative = {t for t in self.q_tokens if t not in LOW_SIGNAL_QUERY_TOKENS}
        self.informative_q_tokens = informative or self.q_tokens
        self.normalized_phrase = _normalize_phrase(query)


def _as_prepared(query: "str | PreparedQuery") -> PreparedQuery:
    return query if isinstance(query, PreparedQuery) else PreparedQuery(query)


def _hashtag_boundaries(tag: str) -> Set[int]:
    """Locate underscores and CamelCase word breaks in the lowercased tag."""
    boundaries = set()
    offset = 0
    for i, ch in enumerate(tag):
        if ch == "_":
            boundaries.update((offset, offset + 1))
        elif i and ch.isupper() and (tag[i - 1].islower() or tag[i + 1:i + 2].islower()):
            boundaries.add(offset)
        offset += len(ch.lower())
    return boundaries


def token_overlap_relevance(
    query: "str | PreparedQuery",
    text: str,
    hashtags: Optional[List[str]] = None,
) -> float:
    """Compute a query-centric relevance score between 0.0 and 1.0.

    The score combines:
    - query coverage
    - informative-token coverage
    - a small precision term to penalize extra noise
    - an exact phrase bonus

    Generic tokens alone are capped below typical relevance filter thresholds.

    Args:
        query: Search query
        text: Content text to match against
        hashtags: Optional list of hashtags (TikTok/Instagram). Concatenated
            hashtags are split to match query tokens (e.g. "claudecode" matches "claude").

    Returns:
        Float between 0.0 and 1.0 (0.5 for empty queries)
    """
    prepared = _as_prepared(query)
    q_tokens = prepared.q_tokens

    # Combine text and hashtags for matching
    combined = text
    if hashtags:
        combined = f"{text} {' '.join(hashtags)}"
    t_tokens = tokenize(combined)

    if hashtags:
        tags = [tag.lower() for tag in hashtags]
        for tag, tag_lower in zip(hashtags, tags):
            boundaries = _hashtag_boundaries(tag) if "_" in tag or tag != tag_lower else set()
            for qt in q_tokens:
                if qt != tag_lower and (
                    tag_lower.startswith(qt)
                    or tag_lower.endswith(qt)
                    or any(
                        start + len(qt) in boundaries and tag_lower.startswith(qt, start)
                        for start in boundaries
                    )
                ):
                    t_tokens.add(qt)
        # Without a visible word boundary, require adjacent query words in order.
        for left, right in pairwise(prepared.normalized_phrase.split()):
            if left in q_tokens and right in q_tokens:
                joined = left + right
                if any(joined in tag for tag in tags):
                    t_tokens.update((left, right))

    if not q_tokens:
        return 0.5  # Neutral fallback for empty/stopword-only queries

    overlap_tokens = q_tokens & t_tokens
    overlap = len(overlap_tokens)
    if overlap == 0:
        return 0.0

    informative_q_tokens = prepared.informative_q_tokens

    coverage = overlap / len(q_tokens)
    informative_overlap = len(informative_q_tokens & t_tokens) / len(informative_q_tokens)
    precision_denominator = min(len(t_tokens), len(q_tokens) + 4) or 1
    precision = overlap / precision_denominator

    phrase_bonus = 0.0
    normalized_query = prepared.normalized_phrase
    normalized_text = _normalize_phrase(combined)
    if normalized_query:
        contained = normalized_query in normalized_text
        if not contained and cjk.has_cjk(normalized_query):
            # CJK has no inter-word spaces, so a multi-token Chinese query like
            # "国产大模型 测评" never appears verbatim in continuous source text
            # ("...国产大模型的最新测评"). Retry the containment with spaces
            # removed so the phrase bonus isn't permanently dead for Chinese.
            # Gated on has_cjk so English ("react hooks") keeps space-sensitive
            # matching and doesn't gain spurious bonuses from concatenation.
            contained = normalized_query.replace(" ", "") in normalized_text.replace(" ", "")
        if contained:
            phrase_bonus = 0.12 if len(normalized_query.split()) > 1 else 0.16

    base = (
        0.55 * (coverage ** 1.35) +
        0.25 * informative_overlap +
        0.20 * precision
    )

    # If we only matched generic query words, keep the score strictly below
    # RELEVANCE_FLOOR so these do not survive any relevance filter by default.
    if informative_q_tokens and not (informative_q_tokens & t_tokens):
        return round(min(GENERIC_ONLY_CAP, base), 2)

    return round(min(1.0, base + phrase_bonus), 2)
