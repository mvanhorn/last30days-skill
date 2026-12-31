"""Best-window extraction for rerankable evidence snippets."""

from __future__ import annotations

import re

from . import cjk, relevance, schema


QUOTE_LIMIT = 400
_QUOTE_SENTENCE_ZONE = 0.6
_SENTENCE_END = re.compile(r"[.!?][\"'\u201d\u2019\u00bb\u203a)\]]*(?=\s)")
_CJK_CLOSERS = "」』）】〉》〕〗〙〛］｝"
_CJK_SENTENCE_END = re.compile(
    rf"(?:[。！？]+…*|(?<=[{cjk._CJK_CHARS}])…+|…+(?=[{_CJK_CLOSERS}]))"
    rf"[\"'\u201d\u2019)\]{_CJK_CLOSERS}]*"
)


def cut_quote(text: str, limit: int = QUOTE_LIMIT) -> str:
    """Shorten a comment to ``limit`` characters without cutting a word.

    Cuts at the last sentence end inside the limit when one falls in its last
    part. ASCII ``.!?`` needs following whitespace. CJK punctuation needs
    no space and can include an ellipsis before a CJK closing mark.
    Without a suitable sentence end, cut at the last word boundary or at
    the limit for an unbroken run. Text that already fits is returned stripped.
    """
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    window = text[: limit + 1]
    ends = [match.end() for match in _SENTENCE_END.finditer(window) if match.end() <= limit]
    ends.extend(
        min(match.end(), limit)
        for match in _CJK_SENTENCE_END.finditer(window)
        if match.start() < limit
    )
    end = max(ends, default=0)
    if end and end >= limit * _QUOTE_SENTENCE_ZONE:
        return window[:end].rstrip()
    space = next((i for i in range(len(window) - 1, -1, -1) if window[i].isspace()), -1)
    if space > 0:
        return window[:space].rstrip()
    return text[:limit]


def _truncate_words(text: str, max_words: int) -> str:
    words, separator = cjk.split_words(text)
    if len(words) <= max_words:
        return text.strip()
    return separator.join(words[:max_words]).strip() + "..."


def _windows(words: list[str], size: int, overlap: int, separator: str = " ") -> list[str]:
    if not words:
        return []
    if len(words) <= size:
        return [separator.join(words).strip()]
    step = max(1, size - overlap)
    # Stop at the window that reaches the last word. Any later window would be a
    # fragment of it, and a short fragment scores higher on precision.
    return [
        separator.join(words[start:start + size]).strip()
        for start in range(0, len(words) - size + step, step)
    ]


def extract_best_snippet(
    item: schema.SourceItem,
    ranking_query: "str | relevance.PreparedQuery",
    max_words: int = 120,
) -> str:
    """Prefer existing snippets, else extract the best matching evidence window."""
    preferred = item.snippet.strip()
    if preferred:
        return _truncate_words(preferred, max_words)

    body = item.body.strip()
    if not body:
        return _truncate_words(item.title, max_words)

    words, separator = cjk.split_words(body)
    candidates = _windows(words, size=min(max_words, 110), overlap=30, separator=separator)
    if not candidates:
        return _truncate_words(body, max_words)

    prepared_query = ranking_query if isinstance(ranking_query, relevance.PreparedQuery) else relevance.PreparedQuery(ranking_query)
    if separator or prepared_query.q_tokens:
        best = max(
            candidates,
            key=lambda candidate: relevance.token_overlap_relevance(prepared_query, candidate),
        )
    else:
        # A one-character query such as "癌" has no tokens, so every window would score the same.
        terms = prepared_query.raw.lower().split()
        best = max(candidates, key=lambda candidate: sum(term in candidate.lower() for term in terms))
    return _truncate_words(best, max_words)
