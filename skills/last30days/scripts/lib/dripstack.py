"""DripStack source for last30days — premium financial newsletter search.

DripStack indexes paid Substack newsletters, analyst writeups, and financial
podcasts. The search endpoint is free and public (no API key); it returns
article metadata including title, publication, date, and a relevance-scored
snippet. Full article summaries and stock picks are behind a paid layer and
are out of scope for this source adapter.

The signal is complementary to the other financial sources: StockTwits gives
retail sentiment, Polymarket gives prediction-market odds, and DripStack gives
what professional analysts and paid newsletter authors are actually writing
about. The search results carry publication attribution (e.g. "SemiAnalysis",
"Bloomberg") which is high-credibility signal for synthesis.

GATING: DripStack search is most valuable for finance, markets, company
analysis, and industry research topics. Like arXiv (science) and Techmeme
(tech news), DripStack is relevance-gated — the search API itself filters
for topic match, so off-topic runs return thin results naturally and the
engine's thin-retry + relevance scoring handles the rest.

API: public, no auth. Search endpoint returns up to 30 items per query.
"""

from __future__ import annotations

import datetime
import re
import sys
import urllib.parse
from typing import Any

from . import dates, http

_BASE_URL = "https://dripstack.xyz"
_SEARCH_URL = f"{_BASE_URL}/api/v1/search"
_UA = "Mozilla/5.0 (last30days dripstack source)"

# Tweets are indexed under a ``twitter-<handle>`` publication with the numeric
# status id as the post slug. That publication slug is not a hostname.
_TWEET_PUBLICATION = re.compile(r"twitter-([A-Za-z0-9_]{1,15})")
_TWEET_ID = re.compile(r"[0-9]+")

_DEPTH_LIMITS = {"quick": 5, "default": 10, "deep": 20}


def _log(msg: str) -> None:
    try:
        from . import log as _enginelog
        _enginelog.source_log("DripStack", msg, tty_only=False)
    except Exception:
        print(f"[DripStack] {msg}", file=sys.stderr)


def _get_json(url: str, timeout: int = 20) -> Any:
    return http.get(url, headers={"User-Agent": _UA}, timeout=timeout, retries=2)


def _published_day(value: Any) -> str | None:
    # Compact calendar dates may arrive as JSON numbers instead of strings.
    if isinstance(value, int) and 10_000_000 <= value <= 99_999_999:
        value = str(value)
    published = dates.parse_date(value)
    return published.date().isoformat() if published else None


def _text(value: Any) -> str:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value).strip()
    return ""


def search_dripstack(
    topic: str,
    from_date: str | None = None,
    to_date: str | None = None,
    *,
    depth: str = "default",
) -> list[dict[str, Any]]:
    """Search DripStack for articles matching the topic.

    Returns a list of raw item dicts from the search API. The free endpoint
    requires no authentication. Results are relevance-ranked by DripStack's
    own scoring (hybrid RRF — blended semantic + keyword match).

    Args:
        topic: The search query (e.g. "AI capex risk", "Tesla earnings").
        from_date: ISO date string for start of window (YYYY-MM-DD). Not sent
            to the API (DripStack search has its own time handling), but
            available for post-filtering if needed.
        to_date: ISO date string for end of window (YYYY-MM-DD).
        depth: One of "quick", "default", "deep" — controls result count.
    """
    limit = _DEPTH_LIMITS.get(depth, 10)
    params = urllib.parse.urlencode({"q": topic, "limit": limit})
    url = f"{_SEARCH_URL}?{params}"

    try:
        data = _get_json(url)
    except Exception as e:
        _log(f"search failed for '{topic}': {e}")
        return []

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return []
    items = [item for item in data["items"] if isinstance(item, dict)]
    if from_date or to_date:
        windowed = []
        dropped = 0
        for item in items:
            published = _published_day(item.get("publishedAt"))
            if published and from_date and published < from_date:
                dropped += 1
                continue
            if published and to_date and published > to_date:
                dropped += 1
                continue
            windowed.append(item)
        if dropped:
            _log(f"dropped {dropped} result(s) outside the {from_date}..{to_date} window")
        items = windowed
    _log(f"search '{topic}': {len(items)} results (confidence: {data.get('matchConfidence', '?')})")
    return items


def parse_dripstack_response(
    items: list[dict[str, Any]],
    query: str = "",
) -> list[dict[str, Any]]:
    """Normalize DripStack search results into engine-style item dicts.

    Each item maps to the same shape as other sources (HN, Reddit, StockTwits):
    id, title, url, author, date, engagement, relevance, why_relevant,
    snippet, metadata.

    DripStack has no engagement signal (upvotes, likes), so engagement is
    empty. Ranking relies on DripStack's own relevanceScore (0-100) which we
    normalize to 0-1, plus recency.
    """
    parsed: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        title = _text(item.get("title"))
        subtitle = _text(item.get("subtitle"))
        snippet_text = _text(item.get("snippet"))
        pub_slug = item.get("publicationSlug")
        pub_slug = pub_slug.strip() if isinstance(pub_slug, str) else ""
        post_slug = _text(item.get("slug"))
        published_at = _published_day(item.get("publishedAt"))

        tweet = _TWEET_PUBLICATION.fullmatch(pub_slug)
        if tweet and _TWEET_ID.fullmatch(post_slug):
            url = f"https://x.com/{tweet.group(1)}/status/{post_slug}"
        elif pub_slug and post_slug:
            url = f"https://{pub_slug}/{post_slug}"
        else:
            url = ""

        raw_score = item.get("relevanceScore", 0)
        try:
            relevance = round(min(1.0, max(0.0, float(raw_score) / 100.0)), 2)
        except (TypeError, ValueError, OverflowError):
            relevance = 0.5

        why_parts = item.get("whyMatched")
        if not isinstance(why_parts, list):
            why_parts = [why_parts]
        why_clean = [
            w.strip() for w in why_parts
            if isinstance(w, str) and w.strip() and "RRF" not in w and "Hybrid" not in w
        ]
        why_relevant = "; ".join(why_clean) if why_clean else f"DripStack newsletter match for: {query}"

        body = subtitle or snippet_text or title

        if tweet:
            author = tweet.group(1)
        else:
            author = pub_slug.replace(".substack.com", "").replace(".com", "")

        parsed.append({
            "id": f"DS{i + 1}",
            "title": title or f"DripStack result {i + 1}",
            "url": url,
            "author": author or None,
            "date": published_at,
            "engagement": {},
            "relevance": relevance,
            "why_relevant": why_relevant,
            "body": body,
            "snippet": snippet_text[:400],
            "metadata": {
                "publication_slug": pub_slug,
                "post_slug": post_slug,
                "relevance_score": raw_score,
                "match_confidence": item.get("matchConfidence"),
                "topic_coverage_ratio": item.get("topicCoverageRatio"),
            },
        })
    return parsed


if __name__ == "__main__":
    topic = " ".join(sys.argv[1:]) or "AI capex"
    today = datetime.date.today()
    since = (today - datetime.timedelta(days=30)).isoformat()

    raw = search_dripstack(topic, from_date=since, depth="default")
    items = parse_dripstack_response(raw, query=topic)

    print(f"Query: {topic} | {len(items)} results")
    for it in items[:10]:
        print(f"  [{it['relevance']:.0%}] {it['title']} ({it['author']}, {it['date'] or 'no date'})")
        if it["snippet"]:
            print(f"    {it['snippet'][:120]}")
