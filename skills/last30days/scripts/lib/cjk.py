"""CJK-aware tokenization for relevance scoring and near-duplicate detection.

The skill ships with zero hard dependencies (pyproject ``dependencies = []``)
so it installs across 50+ Agent Skills hosts as plain Python. Chinese text has
no whitespace word boundaries, so the original ``str.split()`` tokenizers in
relevance.py / dedupe.py collapse a whole sentence into a single token and
break token-overlap scoring and Jaccard de-duplication for Chinese sources
(Xiaohongshu, Bilibili).

``segment(text)`` fixes that. It splits text into maximal CJK and non-CJK runs:

- Non-CJK (ASCII / Latin) runs keep the original ``\\w+`` word behaviour.
- Chinese runs are routed through jieba when it is installed (best quality).
  They fall back to character bigrams when jieba is absent, and runs with kana
  or hangul, which jieba cannot segment, always use bigrams (plus jieba's
  longer words for their Chinese parts). Bigrams are a
  dictionary-free segmentation that still gives robust overlap signal — e.g.
  query "大模型" -> {大模, 模型} overlaps text "国产大模型评测" -> {..大模, 模型..}.

jieba stays OPTIONAL: present -> used; absent -> bigram fallback. We never add
it to the hard dependency set, preserving the install-anywhere property.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import List

# Scripts written without spaces between words. Korean uses spaces.
_UNSPACED_CHARS = r"㐀-䶿一-鿿豈-﫿぀-ヿ"
_CJK_CHARS = _UNSPACED_CHARS + r"가-힯"
_CJK_RE = re.compile(f"[{_CJK_CHARS}]")
_CJK_RUN_RE = re.compile(f"[{_CJK_CHARS}]+")
_KANA_HANGUL_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_LATIN_RE = re.compile(r"\w+")
_CAPTION_UNITS = re.compile(rf"[{_CJK_CHARS}]{{1,2}}|[^{_CJK_CHARS}\W_]+")
_SPACE_WORDS = re.compile(r"\S+")
_UNSPACED_RE = re.compile(f"[{_UNSPACED_CHARS}]")
_UNSPACED_UNITS = re.compile(
    rf"(?:[{_UNSPACED_CHARS}]{{1,2}}[^\w\s]*|[^\s{_UNSPACED_CHARS}]+) ?"
)

CHINESE_STOPWORDS = frozenset(
    {
        "的", "了", "和", "是", "在", "我", "有", "也", "就", "不", "人", "都",
        "一", "一个", "上", "很", "到", "说", "要", "去", "你", "会", "着",
        "没有", "看", "好", "自己", "这", "那", "这个", "那个", "什么", "怎么",
        "为什么", "以及", "或者", "但是", "因为", "所以", "如果", "可以",
        "这样", "那样", "他们", "我们", "你们", "它", "她", "他", "吗", "呢",
        "吧", "啊", "哦", "嗯", "与", "及", "等", "被", "把", "让", "给", "向",
        "还", "再", "又", "从", "对", "为", "以", "之", "其", "中",
    }
)

try:
    import jieba as _jieba  # type: ignore

    _jieba.setLogLevel(60)  # silence dictionary-build chatter on stderr
except Exception:
    _jieba = None


def has_cjk(text: str) -> bool:
    """True if the text contains any CJK / kana / hangul character."""
    return bool(text) and _CJK_RE.search(text) is not None


def caption_word_spans(text: str) -> Iterator[tuple[int, int]]:
    """Size verbatim excerpts by words or nonoverlapping pairs of unspaced characters."""
    pattern = _CAPTION_UNITS if has_cjk(text) else _SPACE_WORDS
    return (match.span() for match in pattern.finditer(text))


def split_words(text: str) -> tuple[list[str], str]:
    """Return the words of ``text`` and the separator that joins them back.

    Two characters of a script written without spaces count as one word.
    """
    words = text.split()
    if not _UNSPACED_RE.search(text):
        return words, " "
    return _UNSPACED_UNITS.findall(" ".join(words)), ""


def _cjk_tokens(run: str) -> List[str]:
    mixed = _KANA_HANGUL_RE.search(run)
    if _jieba is not None and not mixed:
        return [w for w in _jieba.cut(run) if w.strip() and _CJK_RE.search(w)]
    if len(run) <= 1:
        return [run] if run else []
    bigrams = [run[i:i + 2] for i in range(len(run) - 1)]
    if _jieba is None:
        return bigrams
    # jieba splits kana and hangul into single characters, which relevance
    # scoring then drops, so those runs use bigrams. The longer words of their
    # Chinese parts are added, to match the same word in a run without kana.
    return bigrams + [
        w for part in _KANA_HANGUL_RE.split(run) if part for w in _jieba.cut(part) if len(w) > 2
    ]


def segment(text: str) -> List[str]:
    """Tokenize mixed CJK / Latin text into a flat list of lowercased tokens.

    Chinese runs -> jieba words or character bigrams; kana and hangul
    -> bigrams. Latin runs -> ``\\w+`` words.
    Order is preserved; callers that want a set can wrap the result.
    """
    if not text:
        return []
    text = text.lower()
    if not has_cjk(text):
        return _LATIN_RE.findall(text)

    out: List[str] = []
    pos = 0
    for match in _CJK_RUN_RE.finditer(text):
        if match.start() > pos:
            out.extend(_LATIN_RE.findall(text[pos:match.start()]))
        out.extend(_cjk_tokens(match.group()))
        pos = match.end()
    if pos < len(text):
        out.extend(_LATIN_RE.findall(text[pos:]))
    return out
