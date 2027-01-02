"""Shared query preprocessing utilities: noise-word stripping, core subject
extraction, and compound term detection. Used by all search modules."""

import re
from typing import FrozenSet, List, Optional, Set

PREFIXES = [
    'what are the best', 'what is the best', 'what are the latest',
    'what are people saying about', 'what do people think about',
    'how do i use', 'how do you use', 'how can i use', 'how to use',
    'how do you', 'how can i', 'how to',
    'what are', 'what is', 'tips for', 'best practices for',
    'מה יש חדש ב', 'מה יש חדש על', 'מה אנשים אומרים על',
    'מה חדש ב', 'מה חדש על', 'איך להשתמש ב',
    'מהם המוצרים של', 'מה הם', 'מהם',
]

SUFFIXES = [
    'best practices', 'use cases', 'prompt techniques',
    'prompting techniques', 'prompting tips',
]

NOISE_WORDS = frozenset({
    'a', 'an', 'the', 'is', 'are', 'was', 'were', 'and', 'or',
    'of', 'in', 'on', 'for', 'with', 'about', 'to',
    'how', 'what', 'which', 'who', 'why', 'when', 'where',
    'does', 'should', 'could', 'would',
    'best', 'top', 'good', 'great', 'awesome', 'killer',
    'latest', 'new', 'news', 'update', 'updates',
    'trendiest', 'trending', 'hottest', 'hot', 'popular', 'viral',
    'practices', 'features', 'guide', 'tutorial',
    'recommendations', 'advice', 'review', 'reviews',
    'usecases', 'examples', 'comparison', 'versus', 'vs',
    'plugin', 'plugins', 'skill', 'skills', 'tool', 'tools',
    'prompt', 'prompts', 'prompting', 'techniques', 'tips',
    'tricks', 'methods', 'strategies', 'approaches',
    'using', 'uses', 'use',
    'people', 'saying', 'think', 'said', 'lately',
    'מה', 'מי', 'איך', 'למה', 'איפה', 'מתי', 'כמה', 'האם',
    'של', 'על', 'עם', 'אל', 'את', 'בין', 'כי', 'כן', 'לא',
    'יש', 'אין', 'כבר', 'רק', 'גם', 'אבל', 'כך', 'זה', 'זו',
    'חדש', 'חדשים', 'טוב', 'טובים', 'הכי', 'ביותר',
    'מוצרים', 'מבצע', 'מבצעים', 'חדשות', 'עדכונים',
})


SOCIAL_NOISE = frozenset({
    'best', 'top', 'good', 'great', 'awesome',
    'latest', 'new', 'news', 'update', 'updates',
    'trending', 'hottest', 'popular', 'viral',
    'practices', 'features', 'recommendations', 'advice',
    'or', 'and',
})

VIRAL_NOISE = SOCIAL_NOISE | frozenset({
    'killer',
    'prompt', 'prompts', 'prompting',
    'methods', 'strategies', 'approaches',
})


def extract_core_subject(
    topic: str,
    *,
    noise: Optional[FrozenSet[str]] = None,
    max_words: Optional[int] = None,
    strip_suffixes: bool = False,
) -> str:
    """Extract core subject from a verbose search query.

    Strips common question/meta prefixes and noise words to produce a
    compact search-friendly query. Platforms customize via parameters.

    Args:
        topic: Raw user query
        noise: Override noise word set (default: NOISE_WORDS)
        max_words: Cap result to N words (default: no cap)
        strip_suffixes: Also strip trailing multi-word suffixes (bird_x uses this)

    Returns:
        Cleaned query string
    """
    text = topic.lower().strip()
    if not text:
        return text
    text = text.rstrip('?!.').strip() or text

    for p in PREFIXES:
        if text.startswith(p + ' '):
            text = text[len(p):].strip()
            break

    if strip_suffixes:
        for s in SUFFIXES:
            if text.endswith(' ' + s):
                text = text[:-len(s)].strip()
                break

    noise_set = noise if noise is not None else NOISE_WORDS
    words = text.split()
    filtered = [w for w in words if w not in noise_set]

    if max_words is not None and filtered:
        filtered = filtered[:max_words]

    result = ' '.join(filtered) if filtered else text
    return result.rstrip('?!.') if not max_words else (result or topic.lower().strip())


# Chinese has no word boundaries, so these are substring patterns. 比较 and 概率
# stay out on purpose: they appear in news topics ("比较好的手机"). 安装 is
# excluded when it starts 安装包 ("installer package"), a product/news noun.
_ZH_COMPARISON = re.compile(r"对比|区别")
_ZH_HOW_TO = re.compile(r"安装(?!包)|部署|搭建|设置|教程|指南|如何(?!看待)|怎么(?:使用|做|配置)")
# Record only the occurrences of 配置 listed alongside price or parameters.
_ZH_SPEC_TERM = r"(?:价格|價格|参数|參數|(?<![a-z0-9_])pricing(?![a-z0-9_]))"
_ZH_SPEC_JOIN = r"\s*[和与與及、，,]\s*"
_ZH_SPEC_LISTS = (
    re.compile(rf"(?P<config>配置)(?:(?:{_ZH_SPEC_JOIN}|\s+){_ZH_SPEC_TERM}|{_ZH_SPEC_TERM}(?!\w))"),
    re.compile(rf"{_ZH_SPEC_TERM}{_ZH_SPEC_JOIN}(?P<config>配置)(?!\w)"),
)
_ZH_OPINION = re.compile(r"评测|点评|值得|如何看待|怎么看")
_ZH_PRODUCT = re.compile(r"价格|價格|哪款")
_ZH_PREDICTION = re.compile(r"预测|赔率")

# Korean attaches particles to the keyword ("차이가", "가격은"), so \b does not
# work here either. The lookarounds keep out words that only contain a keyword:
# 비교적 (relatively), 차이나 (China), 가이드라인 (guideline), 방법론 (methodology),
# 규제하는 법안 (a bill), 조선 후기 (late Joseon), 기능성 (functional), 전망대
# (observatory), 확률형 (loot-box), 살만 (Salman), 기후기술 (climate tech),
# 후기 인상주의 (Post-Impressionism), 프리뷰 (preview), 역기능 (harmful effect),
# 기능올림픽 (WorldSkills), 스펙트럼 (spectrum), 리스펙 (respect). Inside a
# compound, 후기 has to end the word or take a particle: "노트북후기" (laptop
# reviews) counts and 기후기술 does not. A bare 설치 counts only at the end of
# the topic, because "설치 반대" (opposition to building one) is news.
_KO_COMPARISON = re.compile(r"비교(?!적)|차이(?=점|가|는|를|\s|\?|$)")
_KO_HOW_TO = re.compile(
    r"방법(?!론)|(?:사용|설치|설정)법|[가-힣]는\s*법(?![가-힣])|튜토리얼|가이드(?!라인)|"
    r"설치[\s?？!！.…]*$|어떻게\s*(?:설치|설정|사용|만들|하[나는])"
)
_KO_OPINION = re.compile(
    r"(?<!조선|고려|신라|임신)(?<!조선 |고려 |신라 |임신 )(?<!중)"
    r"(?:(?<![가-힣])후기|후기(?=[가는를와의에글들]|모음|[^가-힣]|$))(?!\s*인상)|(?<!프)리뷰|"
    r"살\s?만(?:한[가지]|할까|하[나냐]|해)|어떻게\s*생각"
)
_KO_PRODUCT = re.compile(
    r"가격|요금|(?<!(?<![가-힣])리)스펙(?![트터타티션])|(?<![역순])기능(?!성|올림픽|대회|사|직|장)"
)
_KO_PREDICTION = re.compile(r"예측|전망(?!대|\s*좋)|확률(?!형)|배당률")


def infer_query_intent(topic: str) -> str:
    """Classify a topic into a coarse intent for adapter query expansion.

    Returns one of: ``comparison``, ``how_to``, ``opinion``, ``product``,
    ``prediction``, ``breaking_news`` (default).

    The ``how_to`` regex covers both prefixed forms (``how to install``)
    and bare imperatives (``configure``, ``troubleshoot``, ``debug``,
    ``fix``). Adapters that previously kept their own copy of this
    classifier had drifted to subtly different word lists; this is the
    superset.

    Polymarket keeps a custom narrower classifier (prediction-only) and
    does NOT delegate here; its expansion only needs that signal.
    """
    text = topic.lower().strip()
    if _ZH_COMPARISON.search(text) or _KO_COMPARISON.search(text) or re.search(
        r"\b(vs|versus|compare|difference between)\b", text
    ):
        return "comparison"
    if re.search(
        r"\b(how to|tutorial|guide|setup|step by step|deploy|install|"
        r"configuration|configure|troubleshoot|troubleshooting|error|errors|"
        r"fix|debug)\b",
        text,
    ):
        return "how_to"
    spec_positions = {
        match.start("config") for pattern in _ZH_SPEC_LISTS for match in pattern.finditer(text)
    }
    if _ZH_HOW_TO.search(text) or _KO_HOW_TO.search(text) or any(
        match.start() not in spec_positions for match in re.finditer("配置", text)
    ):
        return "how_to"
    if _ZH_OPINION.search(text) or _KO_OPINION.search(text) or re.search(
        r"\b(thoughts on|worth it|should i|opinion|review)\b", text
    ):
        return "opinion"
    if spec_positions or _ZH_PRODUCT.search(text) or _KO_PRODUCT.search(text) or re.search(
        r"\b(pricing|feature|features|best .* for)\b", text
    ):
        return "product"
    if _ZH_PREDICTION.search(text) or _KO_PREDICTION.search(text) or re.search(
        r"\b(predict|prediction|odds|forecast|chance)\b", text
    ):
        return "prediction"
    return "breaking_news"


_COMPOUND_BRAND_TOKEN = r'(?:[A-Z][A-Za-z0-9]*|[a-z]+[A-Z][A-Za-z0-9]*)'
_COMPOUND_BRAND_TOKEN_RE = re.compile(rf'^{_COMPOUND_BRAND_TOKEN}$')
_COMPOUND_CAPITALIZED_RUN_RE = re.compile(
    rf"(?<![\w'.\u2019+#&-])(?:{_COMPOUND_BRAND_TOKEN}\s+)+{_COMPOUND_BRAND_TOKEN}"
    rf"(?![\w'\u2019+#&-]|\.\w)"
)
COMPOUND_ENTITY_PHRASE_RE = re.compile(
    rf"^{_COMPOUND_BRAND_TOKEN}(?:\s+{_COMPOUND_BRAND_TOKEN}){{1,2}}$"
)
_COMPOUND_EDGE_NOISE = NOISE_WORDS | frozenset({
    'i', 'you', 'we', 'my', 'your', 'our', 'me', 'can', 'do', 'did',
    'this', 'that', 'from',
    'free', 'cheap', 'recommended', 'favorite', 'favourite',
    'alternative', 'alternatives',
    'workflow', 'workflows',
    'example', 'tutorials',
    'application', 'applications',
    'practice', 'production',
    'case', 'cases',
})
_UNAMBIGUOUS_LEADING_PROMPT_WORDS = frozenset({
    'how', 'what', 'which', 'who', 'why', 'when', 'where',
    'does', 'do', 'did', 'should', 'could', 'would', 'can',
    'is', 'are', 'was', 'were',
    'i', 'you', 'we', 'my', 'your', 'our', 'me',
    'using', 'uses', 'use',
    'latest', 'trending', 'trendiest', 'hottest', 'popular', 'viral',
    'compare', 'versus', 'vs', 'comparison',
    'alternative', 'alternatives',
    'review', 'reviews', 'guide', 'tutorial', 'tutorials',
    'tips', 'tricks', 'recommendations', 'advice',
    'news', 'update', 'updates',
})
_QUESTION_STARTERS = frozenset({'how', 'what', 'which', 'who', 'why', 'when', 'where'})
_SOFT_LEADING_NOISE = (
    _COMPOUND_EDGE_NOISE - _UNAMBIGUOUS_LEADING_PROMPT_WORDS - frozenset({'new', 'on'})
)
_TITLE_CASE_CONNECTORS = frozenset({
    'a', 'an', 'the', 'for', 'of', 'in', 'on', 'to', 'with', 'and', 'or', 'vs',
})
_ENTITY_JOINERS = frozenset({'and', 'or', 'vs'})


def _is_capitalized_or_brand(tok: str) -> bool:
    return tok[0].isupper() or _COMPOUND_BRAND_TOKEN_RE.fullmatch(tok) is not None


def _is_title_cased_prompt(topic: str) -> bool:
    """True when a topic uses Title Case across the whole prompt, leaving no
    case signal to distinguish proper nouns from prompt framing.

    Recognizes:
    - 4+ word strict every-word Title Case ("Best AI Coding Tools For Python
      Developers", "Hermes Agent Actual Use Cases")
    - 3+ word Title-Cased question/how-to prompts starting with a question word
      ("How to Install Docker", "What Is Docker")
    - Standard English Title Case with lowercase minor connectors and at least
      4 capitalized words ("Best AI Coding Tools for Python Developers"), while
      keeping short brand-plus-subject queries ("The Verge on AI") and bare
      entity comparisons/lists ("Claude Code and React Native", "New Balance vs
      On Running", "Best Buy vs Target") eligible.
    """
    alpha_words = [
        tok for tok in re.findall(r"\w+(?:['\u2019-]\w+)*", topic)
        if tok[0].isalpha()
    ]
    if len(alpha_words) < 3:
        return False
    all_capped = all(_is_capitalized_or_brand(tok) for tok in alpha_words)
    if all_capped and len(alpha_words) >= 4:
        return True
    lowercase_words = [tok for tok in alpha_words if not _is_capitalized_or_brand(tok)]
    if not all(tok in _TITLE_CASE_CONNECTORS for tok in lowercase_words):
        return False
    if alpha_words[0].lower() in _QUESTION_STARTERS:
        return True
    if len(alpha_words) < 4:
        return False
    non_connector_words = [tok for tok in alpha_words if tok not in _TITLE_CASE_CONNECTORS]
    if len(non_connector_words) < 4:
        return False
    if all(tok in _ENTITY_JOINERS for tok in lowercase_words) and not any(
        tok.lower() in _UNAMBIGUOUS_LEADING_PROMPT_WORDS for tok in non_connector_words
    ):
        return False
    return True


def extract_compound_terms(topic: str) -> List[str]:
    """Detect multi-word terms that should be quoted in search queries.

    Identifies:
    - Hyphenated terms: "multi-agent", "vc-backed"
    - Short capitalized/brand multi-word names (2-3 words): "Claude Code",
      "React Native", "GitHub Actions", "MacBook Pro", "DeepSeek R1",
      "iPhone Pro", "New Balance", "On Running", "Best Buy", "Best Egg",
      "The Verge"

    Anchored to full Unicode/symbol-safe word boundaries so PascalCase and
    camelCase brands are never sliced mid-word, requires mixed-case brand
    tokens (avoiding ALL-CAPS generic phrases like "Best VPN" / "Top CRM"),
    and skips full Title-Cased prompts or runs longer than 3 words after
    trimming noise/intent-modifier edges.
    """
    terms: List[str] = []

    for match in re.finditer(r'\b\w+-\w+(?:-\w+)*\b', topic):
        terms.append(match.group())

    if _is_title_cased_prompt(topic):
        return terms

    for match in _COMPOUND_CAPITALIZED_RUN_RE.finditer(topic):
        words = match.group().split()
        while words and (
            words[0].lower() in _UNAMBIGUOUS_LEADING_PROMPT_WORDS
            or (len(words) > 2 and words[0].lower() in _SOFT_LEADING_NOISE)
        ):
            words.pop(0)
        while words and words[-1].lower() in _COMPOUND_EDGE_NOISE:
            words.pop()
        if (
            len(words) == 2
            and words[0].lower() in _COMPOUND_EDGE_NOISE
            and words[1].isupper()
        ):
            continue
        if (
            2 <= len(words) <= 3
            and not all(len(w) == 1 for w in words)
            and not all(w.lower() in _COMPOUND_EDGE_NOISE for w in words)
        ):
            phrase = " ".join(words)
            if phrase not in terms:
                terms.append(phrase)

    return terms


def leading_mentions(text: Optional[str]) -> List[str]:
    """Return the handles a post is directed at: the leading run of @mentions in the text.

    X replies open with the target handle(s) (e.g. "@someone thanks!"), so the
    leading run identifies who the post is addressed to. A mention later in the
    body is not a reply target and is intentionally ignored. Returns normalized
    (``@``-stripped, lowercased) handles, in order. Shared by every X-shaped
    source adapter (bird, xquik) so leading-mention parsing has one definition.
    """
    out: List[str] = []
    for token in (text or "").split():
        tok = token.strip(",.:;!?")
        if tok.startswith("@") and len(tok) > 1:
            out.append(tok[1:].lower())
        else:
            break
    return out
